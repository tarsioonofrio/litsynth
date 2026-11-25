"""Orquestrador: executa as etapas em ordem, retomável (estado no SQLite), com gate do Reviewer antes da síntese."""
import os
from pathlib import Path

from . import obs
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
    con = connect(root / "lit-review.db")
    cur = advisor.latest(con)
    if not cur or not cur[2]:
        raise SystemExit("lit-review: aprove um plano antes (lit-review plan / approve).")
    _, task, _ = cur
    os.environ.setdefault("CANDIDATE_MODEL", cfg["models"]["candidate"])
    os.environ.setdefault("REVIEWER_MODEL", cfg["models"]["reviewer"])

    def log(model, prompt, resp, secs):
        con.execute("INSERT INTO runs(stage,role,model,prompt,response,seconds) VALUES(?,?,?,?,?,?)",
                    ("run", "llm", model, prompt, resp, secs))
        con.commit()

    for st in [s for s in ORDER if s in task.stages and (not only or s in only)]:
        if _done(con, st) and not force:
            say(f"[{st}] já feito (use --force para refazer)")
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
                            say("  scopus: sem ELSEVIER_API_KEY (pulando)")
                            continue
                        q_text = q.scopus_query if src == "scopus" else " ".join(
                            w for w in q.scopus_query.replace("TITLE-ABS-KEY", "").replace("(", " ").replace(")", " ")
                            .replace('"', " ").split() if w.upper() not in ("AND", "OR"))[:200]
                        try:
                            say(f"  {run_search(con, root / 'cache', src, q_text, 50)}")
                        except Exception as e:  # noqa: BLE001
                            say(f"  {src}: erro {type(e).__name__}: {str(e)[:120]}")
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
                    res = fetch({"arxiv_id": r["arxiv_id"], "doi": r["doi"]}, root / "pdfs", agent) if (r["arxiv_id"] or r["doi"]) \
                        else {"status": "pending", "source": "none", "error": "sem DOI/arXiv"}
                    con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,source,sha256,status,error) VALUES(?,?,?,?,?,?)",
                                (r["id"], res.get("path"), res.get("source"), res.get("sha256"), res["status"], res.get("error")))
                    con.commit()
                    say(f"  #{r['id']} {res['status']} {res.get('source', '')}")
            elif st == "index":
                from .index import index_candidate
                for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                    say(f"  #{r['candidate_id']}: {index_candidate(con, r['candidate_id'], r['path'])} trechos")
            elif st == "extract":
                from .agents.extract import extract_candidate
                for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                    try:
                        say(f"  #{r['candidate_id']}: {extract_candidate(con, r['candidate_id'], r['path'], task, log)}")
                    except Exception as e:  # noqa: BLE001  (um artigo com problema não derruba a etapa)
                        obs.error("extract.candidate", e, candidate_id=r["candidate_id"], path=r["path"])
                        say(f"  #{r['candidate_id']}: ERRO {type(e).__name__}: {str(e)[:200]} (detalhes: lit-review debug)")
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
                    raise SystemExit("lit-review: gate do Reviewer — há evidências sem revisão; rode a etapa review antes.")
                from .agents.synth import synthesize
                res = synthesize(con, task.question, model=os.environ.get("SYNTH_MODEL_OVERRIDE") or cfg["models"].get("synth"))
                if res.get("note"):
                    say(f"  AVISO: {res['note']}")
                out = root / "outputs" / "synthesis.md"
                out.write_text(f"# Síntese\n\n**Pergunta:** {task.question}\n\n{res.get('text', '')}\n\n## Referências citadas\n{res.get('refs', '')}\n\n"
                               f"_modelo: {res.get('model')}; citações inválidas: {res.get('invalid_citations')}_\n"
                               + (f"\n> AVISO: {res['note']}\n" if res.get("note") else ""))
                say(f"  salvo em {out} (ok={res['ok']}, inválidas={res.get('invalid_citations')})")
                if not res["ok"]:
                    raise SystemExit("lit-review: síntese com citações inválidas ou ausentes; ver outputs/synthesis.md")
        except SystemExit:
            obs.event("stage_stop", stage=st, secs=round(__import__("time").time() - t0, 1))
            raise
        except Exception as e:  # noqa: BLE001
            obs.error("stage", e, stage=st, secs=round(__import__("time").time() - t0, 1))
            raise
        obs.event("stage_done", stage=st, secs=round(__import__("time").time() - t0, 1))
        _mark(con, st)
