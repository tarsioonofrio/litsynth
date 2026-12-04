"""Orchestrator: runs the steps in order, resumable (state in SQLite), with the Reviewer gate before the synthesis."""
import os
from pathlib import Path

from . import backends, names, obs
from .agents import advisor
from .db import connect

ORDER = ["search", "screen", "fetch", "index", "extract", "review", "verify", "synthesize"]


def _done(con, stage: str) -> bool:
    r = con.execute("SELECT value FROM meta WHERE key=?", (f"done:{stage}",)).fetchone()
    return bool(r and r[0] == "1")


def _mark(con, stage: str, v: str = "1") -> None:
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (f"done:{stage}", v))
    con.commit()


def run(root: Path, cfg: dict, only: list[str] | None = None, force: bool = False, say=print) -> None:
    con = connect(names.database(root))
    cur = advisor.latest(con)
    if not cur or not cur[2]:
        raise SystemExit("litsynth: approve a plan first (litsynth plan / approve).")
    _, task, _ = cur
    os.environ.setdefault("ADVISOR_MODEL", cfg["models"]["advisor"])
    os.environ.setdefault("CANDIDATE_MODEL", cfg["models"]["candidate"])
    os.environ.setdefault("REVIEWER_MODEL", backends.checker(cfg["models"]))

    def log(model, prompt, resp, secs):
        con.execute("INSERT INTO runs(stage,role,model,prompt,response,seconds) VALUES(?,?,?,?,?,?)",
                    ("run", "llm", model, prompt, resp, secs))
        con.commit()

    for st in [s for s in ORDER if s in task.stages and (not only or s in only)]:
        if _done(con, st) and not force and not (st == "synthesize" and only):
            say(f"[{st}] already done (use --force to redo)")
            continue
        say(f"[{st}] ...")
        t0 = __import__("time").time()
        obs.event("stage_start", stage=st)
        try:
            if st == "search":
                from .tools.search import run_search
                for q in task.queries:
                    for src in ("scopus", "openalex", "arxiv"):
                        if src == "scopus" and not os.environ.get("ELSEVIER_API_KEY"):
                            say("  scopus: no ELSEVIER_API_KEY (skipping)")
                            continue
                        q_text = q.scopus_query if src == "scopus" else " ".join(
                            w for w in q.scopus_query.replace("TITLE-ABS-KEY", "").replace("(", " ").replace(")", " ")
                            .replace('"', " ").split() if w.upper() not in ("AND", "OR"))[:200]
                        try:
                            say(f"  {run_search(con, root / 'cache', src, q_text, 50)}")
                        except backends.QuotaExhausted:
                            raise
                        except Exception as e:  # noqa: BLE001
                            say(f"  {src}: error {type(e).__name__}: {str(e)[:120]}")
            elif st == "screen":
                from .agents.screen import screen_candidates
                say(f"  {screen_candidates(con, task, log=log)}")
            elif st == "fetch":
                from .inbox import import_inbox
                from .tools.fetch import fetch
                from .tools.fetch.browser import BrowserAgent
                say(f"  inbox: {import_inbox(con, root, say)}")
                agent = BrowserAgent(cfg["browser"]["max_steps"], cfg["browser"]["min_interval_s"])
                for r in con.execute("SELECT c.id,c.doi,c.arxiv_id,c.title FROM candidates c LEFT JOIN pdfs p ON p.candidate_id=c.id "
                                     "WHERE c.status IN ('include','maybe') AND (p.status IS NULL OR p.status!='ok')").fetchall():
                    res = fetch({"arxiv_id": r["arxiv_id"], "doi": r["doi"], "title": r["title"]}, root / "pdfs", agent)
                    con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,source,sha256,status,error) VALUES(?,?,?,?,?,?)",
                                (r["id"], res.get("path"), res.get("source"), res.get("sha256"), res["status"], res.get("error")))
                    con.commit()
                    say(f"  #{r['id']} {res['status']} {res.get('source', '')}")
            elif st == "index":
                from .index import index_candidate
                for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                    say(f"  #{r['candidate_id']}: {index_candidate(con, r['candidate_id'], r['path'])} excerpts")
            elif st == "extract":
                from .agents.extract import extract_candidate
                for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                    try:
                        say(f"  #{r['candidate_id']}: {extract_candidate(con, r['candidate_id'], r['path'], task, log)}")
                    except backends.QuotaExhausted:
                        raise
                    except Exception as e:  # noqa: BLE001  (one article with a problem does not bring down the step)
                        obs.error("extract.candidate", e, candidate_id=r["candidate_id"], path=r["path"])
                        say(f"  #{r['candidate_id']}: ERROR {type(e).__name__}: {str(e)[:200]} (details: litsynth debug)")
                con.execute("DELETE FROM meta WHERE key='done:review'")
            elif st == "review":
                from .agents.review import review_evidence
                say(f"  {review_evidence(con, task.question, log)}")
            elif st == "verify":
                from .verify import verify_candidates
                say(f"  {verify_candidates(con, root / 'cache', say=say)}")
            elif st == "synthesize":
                pending = con.execute("SELECT count(*) FROM evidence WHERE verified=1 AND reviewed=0").fetchone()[0]
                if pending or not _done(con, "review"):
                    raise SystemExit("litsynth: Reviewer gate — there is evidence without review; run the review step first.")
                from .agents.survey import write_survey
                res = write_survey(con, root, task, cfg["models"], say=say, log=log)
                say(f"  review saved to {res['html']}: {res['words']} words, {res['sections']} thematic sections, "
                    f"{res['references']} references")
                if res["open_issues"] or res["skipped"]:
                    say(f"  WARNING: {res['open_issues']} paragraphs with reservations (outputs/review_checks.html); "
                        f"{res['skipped']} articles not processed")
                if res["editor_warning"]:
                    say(f"  WARNING: {res['editor_warning']}")
        except SystemExit:
            obs.event("stage_stop", stage=st, secs=round(__import__("time").time() - t0, 1))
            raise
        except backends.QuotaExhausted:
            raise
        except Exception as e:  # noqa: BLE001
            obs.error("stage", e, stage=st, secs=round(__import__("time").time() - t0, 1))
            raise
        obs.event("stage_done", stage=st, secs=round(__import__("time").time() - t0, 1))
        _mark(con, st)
