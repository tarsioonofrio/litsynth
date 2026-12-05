"""`study replay`: redoes the study only from what is recorded and compares with what it says.

Nothing is searched in the databases or asked of models: a request without a recording is "not verifiable". These are checks per
step, from the raw data to the report (database responses -> records; calls -> decisions and answers; database -> reports), not a
new run of the study. Each ends in "same", "different" or "not verifiable" (with the reason).
"""
import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import tomllib
import zipfile
from collections import Counter
from pathlib import Path

from .. import fulltext, names, obs, record, report_html
from ..agents.survey import MAX_PAPER_CHARS, body_text
from ..index import pdf_pages
from ..llm import _extract_json
from ..project import embedding_settings
from . import answers, citations, flow, manual, mapping, protocol, ranked, screen, search, select, slr, snowball
from .evidence import esc
from .stability import copy_database

SAME, DIFF, UNKNOWN = "same", "different", "not verifiable"
LABEL = {"integrity": "Package files match SHA256SUMS", "responses": "Recorded database responses match their SHA-256",
         "search": "Database queries: records rebuilt from the responses", "snowball": "Snowballing: lists rebuilt from the responses",
         "citations": "Citation graph: reference lists rebuilt from the responses", "decisions": "Screening decisions: rebuilt from the model answers",
         "answers": "Classification, quality and extraction: rebuilt from the model answers",
         "texts": "Paper text: extracted again from the files", "reports": "Reports: generated again from the database"}
SHOWN = 100


class Results:
    def __init__(self):
        self.rows: list[tuple[str, str, str, str]] = []  # step, state, what, detail

    def add(self, stage: str, status: str, what: str, detail: str = "") -> None:
        self.rows.append((stage, status, what, detail))

    def compare(self, stage: str, what: str, expected, got) -> None:
        if expected == got:
            self.add(stage, SAME, what)
            return
        if isinstance(expected, list) and isinstance(got, list):  # shows only what differs
            expected, got = [x for x in expected if x not in got], [x for x in got if x not in expected]
        self.add(stage, DIFF, what, f"recorded {str(expected)[:300]} | rebuilt {str(got)[:300]}")

    def totals(self, stage: str) -> Counter:
        return Counter(s for st, s, _, _ in self.rows if st == stage)


class Source:
    """Where the recording is: the project, or a package opened in a temporary folder."""

    def __init__(self, con, records: Path, outputs: Path, config: Path, pdfs: Path | None = None):
        self.con, self.records, self.outputs, self.config, self.pdfs = con, records, outputs, config, pdfs

    def pdf(self, cid: int, path: str) -> Path:
        if self.pdfs is None:
            p = Path(path)
            return p if p.is_absolute() else self.records / p
        return self.pdfs / str(cid) / Path(path).name


@contextlib.contextmanager
def _opened(con, root: Path, study: str, given: Path | None, tmp: Path, found: Results):
    if given is None:
        yield Source(con, root, protocol.folder(root, study), names.config(root))
        return
    if not given.is_file():
        raise SystemExit(f"litsynth: package not found: {given}")
    base = tmp / "package"
    try:
        with zipfile.ZipFile(given) as z:
            z.extractall(base)  # zipfile discards absolute paths and ".."
        sums = dict(line.split("  ", 1)[::-1] for line in (base / "SHA256SUMS").read_text().splitlines())
        manifest = json.loads((base / "manifest.json").read_text())
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        obs.error("study.replay.package", e, path=str(given))
        raise SystemExit(f"litsynth: {given} is not a study package: {type(e).__name__}: {e}") from e
    if manifest.get("study") != study:
        raise SystemExit(f"litsynth: the package is of study '{manifest.get('study')}'; use --study {manifest.get('study')}.")
    present = {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()} - {"SHA256SUMS"}
    for name in sorted(present | set(sums)):
        ok = name in present and name in sums and record.sha256(base / name) == sums[name]
        found.add("integrity", SAME if ok else DIFF, name, "" if ok else "missing, extra or changed")
    target = names.database(base)
    packaged = copy_database_from(target, tmp / "package.db")
    try:
        yield Source(packaged, base, base / "outputs" / study, names.config(base), base / "pdfs")
    finally:
        packaged.close()


def copy_database_from(source: Path, target: Path):
    from ..db import connect
    if not source.is_file():
        raise SystemExit("litsynth: the package does not bring the database (litsynth.db).")
    shutil.copy2(source, target)  # opening creates new columns: never on the checked file
    return connect(target)


# ---------------------------------------------------------------- database responses

def _responses(rep: record.Replay, found: Results) -> None:
    for entries in rep.responses.values():
        for x in entries:
            if not x.get("stored"):
                continue
            try:
                rep.body(x)
                found.add("responses", SAME, x["id"])
            except (record.ReplayMiss, OSError, EOFError, ValueError) as e:
                found.add("responses", DIFF, x["id"], str(e)[:300])


def _miss(found: Results, stage: str, what: str, e: Exception) -> None:
    obs.error("study.replay", e, stage=stage, what=what)
    found.add(stage, UNKNOWN, what, f"{type(e).__name__}: {e}"[:400])


def _search(src: Source, study: str, rep: record.Replay, tmp: Path, found: Results) -> None:
    runs = src.con.execute("SELECT * FROM query_runs WHERE study=? AND complete=1 ORDER BY id", (study,)).fetchall()
    scratch = copy_database(src.con, tmp / "search.db")
    for run in runs:
        what = f"{run['source']} query run {run['id']} ({run['ts'][:10]})"
        if not run["responses"]:
            found.add("search", UNKNOWN, what, "no recorded response (run before this version)")
            continue
        rep.prefer = set(json.loads(run["responses"]))
        try:
            q = protocol.Query(source=run["source"], query=run["query"])
            if q.source in manual.SOURCES:  # the way recorded in the run, whatever this machine has configured now
                note, how = json.loads(run["note"] or "{}"), manual.method(run)
                opened = note.get("open")
                own = run["total"] - (opened["total"] if opened else 0)
                if how == "manual":  # read again from the saved export files
                    files = [i for i in json.loads(run["responses"]) if not opened or i not in opened["responses"]]
                    items, total = manual.recorded(rep.root, q.source, files, run["pilot"]), own
                else:
                    items, total = search.retrieve(q, tmp / f"cache-{run['id']}", max(own, 1), pilot=run["pilot"], how=how,
                                                   page=search.recorded_page(q.source, how, note.get("databases")))
                if opened and not opened.get("failed"):
                    found_open, _ = search.retrieve(q, tmp / f"open-{run['id']}", max(opened["total"], 1), pilot=run["pilot"],
                                                    how="other_db",
                                                    page=search.recorded_page(q.source, "other_db", opened["databases"]))
                    items, total = found_open + items, total + opened["total"]
            elif q.source in ranked.SOURCES:
                items, total, _ = search.retrieve_ranked(q, tmp / f"cache-{run['id']}", run["top"])
            else:
                items, total = search.retrieve(q, tmp / f"cache-{run['id']}", max(run["total"], 1), pilot=run["pilot"])
        except Exception as e:  # noqa: BLE001
            _miss(found, "search", what, e)
            continue
        ids: list[int] = []
        search.add_candidates(scratch, items, ids)  # the same deduplication; on a copy
        hits = {r[0] for r in src.con.execute("SELECT candidate_id FROM hits WHERE run_id=?", (run["id"],))}
        found.compare("search", what, (run["total"], run["retrieved"], sorted(hits)), (total, len(items), sorted(set(ids))))
    scratch.close()


def _snowball(src: Source, study: str, rep: record.Replay, tmp: Path, found: Results) -> None:
    runs = src.con.execute("SELECT * FROM snow_runs WHERE study=? AND parent_id IS NOT NULL AND complete=1 ORDER BY id", (study,)).fetchall()
    scratch = copy_database(src.con, tmp / "snowball.db")
    for run in runs:
        if run["note"] not in ("", snowball.UNAVAILABLE):
            continue  # access refusal, limit or accepted gap: there is no list to rebuild
        what = f"{run['source']} {run['direction']} of paper {run['parent_id']} (run {run['id']})"
        if not run["responses"] or not run["input"]:
            found.add("snowball", UNKNOWN, what, "no recorded response (run before this version)")
            continue
        rep.prefer = set(json.loads(run["responses"]))
        snowball._found.clear()
        try:
            items = snowball.NEIGHBOURS[run["source"]](json.loads(run["input"]), run["direction"], 10**9)
            if run["source"] == "scopus" and items:
                snowball.complete_records(items, lambda s: None)
        except Exception as e:  # noqa: BLE001
            _miss(found, "snowball", what, e)
            continue
        ids: list[int] = []
        if items:
            search.add_candidates(scratch, items, ids)
        linked = {r[0] for r in src.con.execute("SELECT candidate_id FROM snow_links WHERE run_id=?", (run["id"],))}
        found.compare("snowball", what, (bool(run["note"]), run["found"], sorted(linked)),
                      (items is None, len(items or []), sorted(set(ids) - {run["parent_id"]})))
    snowball._found.clear()
    scratch.close()


def _citation_lists(src: Source, study: str, rep: record.Replay, found: Results) -> None:
    for run in src.con.execute("SELECT * FROM cite_runs WHERE study=? AND complete=1 ORDER BY id", (study,)).fetchall():
        if run["note"] not in ("", snowball.UNAVAILABLE):
            continue
        what = f"{run['source']} references of paper {run['paper_id']} (run {run['id']})"
        if not run["responses"] or not run["input"]:
            found.add("citations", UNKNOWN, what, "no recorded response (run before this version)")
            continue
        rep.prefer = set(json.loads(run["responses"]))
        snowball._found.clear()
        try:
            items = snowball.NEIGHBOURS[run["source"]](json.loads(run["input"]), "backward", 10**9)
        except Exception as e:  # noqa: BLE001
            _miss(found, "citations", what, e)
            continue
        key = lambda x: [str(x[k] or "") for k in ("doi", "arxiv_id", "eid", "title", "year")]  # noqa: E731
        stored = sorted(key(r) for r in src.con.execute("SELECT * FROM cite_refs WHERE run_id=?", (run["id"],)))
        rebuilt = sorted(key({k: i.get(k) for k in ("doi", "arxiv_id", "eid", "title", "year")}) for i in items or [])
        found.compare("citations", what, stored, rebuilt)
    snowball._found.clear()


# ---------------------------------------------------------------- model responses

def _vote(call: dict, phase: str, role: str, cid: int) -> str:
    raw = _extract_json(call["response"])
    if role == "final":
        return screen.Ruling.model_validate_json(raw).decision
    if phase == "title":
        return next(v.decision for v in screen.Votes.model_validate_json(raw).votes if v.id == cid)
    return screen.FullVote.model_validate_json(raw).decision


def _decisions(src: Source, study: str, found: Results) -> None:
    calls = {c["id"]: c for c in record.read_calls(src.records)}
    rows = src.con.execute("SELECT * FROM decisions WHERE study=? ORDER BY phase, candidate_id, role", (study,)).fetchall()
    by = {(r["phase"], r["crit"], r["candidate_id"], r["role"]): r for r in rows}
    for r in rows:
        what = f"{r['phase']} paper {r['candidate_id']} role {r['role']}"
        if r["model"] == "acordo":
            a, b = (by.get((r["phase"], r["crit"], r["candidate_id"], role)) for role in ("A", "B"))
            found.compare("decisions", what, (r["decision"],) * 2, tuple(x["decision"] if x else None for x in (a, b)))
            continue
        if r["model"] == screen.SINGLE:
            a = by.get((r["phase"], r["crit"], r["candidate_id"], "A"))
            expected = None if not a else "include" if a["decision"] == "unsure" else a["decision"]
            found.compare("decisions", what, r["decision"], expected)
            continue
        used = [calls[i] for i in json.loads(r["calls"] or "[]") if i in calls and "response" in calls[i]]
        if not used:
            found.add("decisions", UNKNOWN, what, "no recorded model call")
            continue
        got, why = None, ""
        for call in reversed(used):  # the last valid answer is the one that counted
            try:
                got = _vote(call, r["phase"], r["role"], r["candidate_id"])
                break
            except (ValueError, StopIteration) as e:
                why = f"{type(e).__name__}: {e}"[:200]
        if got is None:
            found.add("decisions", DIFF, what, f"the recorded answer does not hold this decision: {why}")
        else:
            found.compare("decisions", what, r["decision"], got)


def _priorities(src: Source, study: str, found: Results) -> None:
    """Are the priority selection scores the ones in the recorded answers?"""
    calls = {c["id"]: c for c in record.read_calls(src.records)}
    rows: dict = {}
    for r in src.con.execute("SELECT * FROM answers WHERE study=? AND kind=? ORDER BY candidate_id, role, item", (study, select.KIND)):
        rows.setdefault((r["candidate_id"], r["role"], r["version"]), []).append(r)
    for (cid, role, _), group in rows.items():
        what = f"priority scores paper {cid} role {role}"
        got = None
        for i in reversed(json.loads(group[0]["calls"] or "[]")):
            try:
                papers = select.Scores.model_validate_json(_extract_json(calls[i]["response"])).papers
                paper = next(x for x in papers if x.id == cid)
                got = {s.item.strip().upper(): str(max(0, min(s.score, 2))) for s in paper.scores}
                break
            except (ValueError, StopIteration, KeyError) as e:
                obs.event("replay_priority_unreadable", call=i, error=type(e).__name__)
        if got is None:
            found.add("decisions", UNKNOWN, what, "no readable recorded model call")
        else:
            found.compare("decisions", what, {r["item"]: r["value"] for r in group}, {r["item"]: got.get(r["item"]) for r in group})


def _workspace(src: Source, target: Path):
    """Copy of the database with the PDFs pointing to where they are in this replay."""
    con = copy_database(src.con, target)
    for r in con.execute("SELECT candidate_id, path FROM pdfs WHERE status='ok'").fetchall():
        con.execute("UPDATE pdfs SET path=? WHERE candidate_id=?", (str(src.pdf(r["candidate_id"], r["path"])), r["candidate_id"]))
    con.commit()
    return con


def _missing_pdfs(con) -> list[int]:
    return [r[0] for r in con.execute("SELECT candidate_id, path FROM pdfs WHERE status='ok'") if not Path(r[1]).is_file()]


def _answer_rows(con, study: str, kind: str, version: str, cid: int) -> list:
    return [tuple(r) for r in con.execute(
        "SELECT role, item, value, coalesce(quote, ''), page, verified, model FROM answers WHERE study=? AND kind=? AND version=? "
        "AND candidate_id=? ORDER BY role, item", (study, kind, version, cid))]


def _linked(con, table: str, where: str = "", args: tuple = ()) -> set[str]:
    return {i for r in con.execute(f"SELECT calls FROM {table} WHERE calls IS NOT NULL{where}", args) for i in json.loads(r[0])}


def _recorded_models(con, calls: dict, study: str, kind: str, version: str, cid: int, models: dict) -> dict:
    """The models that answered about this article (they may not be those of the current configuration file)."""
    rows = con.execute("SELECT role, model, calls FROM answers WHERE study=? AND kind=? AND version=? AND candidate_id=?",
                       (study, kind, version, cid)).fetchall()
    by = {r["role"]: r["model"] for r in rows}
    if kind == "quality":
        found = {"A": by.get("A"), "B": by.get("B") or "none"}  # the result is computed by the code; without B, only one assessed
    else:
        found = {"A": by.get("final")}
        if kind == "extraction":  # the Reviewer checks without saving an answer of its own: it is in the linked calls
            linked = [calls[i]["model"] for r in rows for i in json.loads(r["calls"] or "[]") if i in calls]
            found["B"] = next((m for m in reversed(linked) if m != found["A"]), None)
    return {role: found.get(role) or model for role, model in models.items()}


def _report_models(con, study: str, name: str, current: dict) -> dict:
    row = con.execute("SELECT value FROM meta WHERE key=?", (f"report_models:{study}:{name}",)).fetchone()
    return json.loads(row[0]) if row else current


def _answers(src: Source, study: str, p, models: dict, rep: record.Replay, tmp: Path, found: Results) -> None:
    kinds = []
    if "mapping" in p.methods and src.con.execute("SELECT 1 FROM schemes WHERE study=?", (study,)).fetchone():
        kinds.append(("classification", mapping.answer_version(src.con, study, p)))
    if "review" in p.methods:
        kinds += [(k, slr.versions(p)[k]) for k in ("quality", "extraction")]
    for kind, version in kinds:
        con = _workspace(src, tmp / f"{kind}.db")
        have = {r[0] for r in con.execute("SELECT candidate_id FROM answers WHERE study=? AND kind=? AND version=?", (study, kind, version))}
        unlinked = {r[0] for r in con.execute("SELECT candidate_id FROM answers WHERE study=? AND kind=? AND version=? AND calls IS NULL",
                                              (study, kind, version))}
        absent = set(_missing_pdfs(con))
        for cid in sorted(have & (unlinked | absent)):
            found.add("answers", UNKNOWN, f"{kind} paper {cid}", "PDF not available" if cid in absent else "no recorded model call")
        todo = sorted(have - unlinked - absent)
        rep.prefer = _linked(con, "answers", " AND study=? AND kind=? AND version=?", (study, kind, version))
        if not todo:
            con.close()
            continue
        before = {c: _answer_rows(con, study, kind, version, c) for c in todo}
        earlier = set()  # quality decided by a third model (previous versions): checks only the two assessments
        if kind == "quality":
            earlier = {r[0] for r in con.execute("SELECT candidate_id FROM answers WHERE study=? AND kind=? AND version=? AND "
                                                 "role='final' AND model!=?", (study, kind, version, slr.RULE))}
        calls = {c["id"]: c for c in record.read_calls(src.records)}
        groups: dict[tuple, list[int]] = {}
        for cid in todo:
            used = _recorded_models(con, calls, study, kind, version, cid, models)
            groups.setdefault(tuple(sorted(used.items())), []).append(cid)
        said: list[str] = []
        for used, ids in groups.items():  # deletes and redoes one group at a time, with its models
            con.execute(f"DELETE FROM answers WHERE study=? AND kind=? AND version=? AND candidate_id IN ({','.join('?' * len(ids))})",
                        (study, kind, version, *ids))
            con.commit()
            try:
                if kind == "classification":
                    mapping.classify(con, study, p, dict(used), said.append, 1)
                elif kind == "quality":
                    slr.quality(con, study, p, dict(used), said.append, 1, True)
                else:
                    slr.extract(con, study, p, dict(used), said.append, 1, True)
            except (Exception, SystemExit) as e:  # noqa: BLE001
                obs.error("study.replay.answers", e, kind=kind)
                said.append(f"{type(e).__name__}: {e}")
        reason = next((s.strip() for s in said if "ERROR" in s or "Error" in s or "litsynth:" in s), "")
        for cid, rows in before.items():
            got = _answer_rows(con, study, kind, version, cid)
            if cid in earlier:
                found.add("answers", UNKNOWN, f"{kind} paper {cid} final", "settled by a third model by an earlier tool version")
                rows, got = ([x for x in group if x[0] != "final"] for group in (rows, got))
            if not got:
                found.add("answers", UNKNOWN, f"{kind} paper {cid}", reason[:400] or "the step did not produce an answer")
            else:
                found.compare("answers", f"{kind} paper {cid}", rows, got)
        con.close()


def _texts(src: Source, found: Results) -> None:
    recorded: dict[int, set[str]] = {}
    for x in record.read_lines(record.texts_path(src.records)):
        recorded.setdefault(x["candidate_id"], set()).add(x["sha256"])
    paths = dict(src.con.execute("SELECT candidate_id, path FROM pdfs WHERE status='ok'").fetchall())
    for cid, shas in sorted(recorded.items()):
        what = f"paper {cid}"
        pdf = src.pdf(cid, paths[cid]) if cid in paths else None
        if not pdf or not pdf.is_file():
            found.add("texts", UNKNOWN, what, "PDF not available")
            continue
        try:
            html = fulltext.text(str(pdf))
            if html:
                variants = [html, html[:150_000], "(Text converted from the authors' LaTeX: it has no page numbers, so set page to "
                            "null.)\n" + html[:MAX_PAPER_CHARS]]
            else:
                variants = [body_text(pdf_pages(str(pdf)))]
        except Exception as e:  # noqa: BLE001  (unreadable PDF)
            _miss(found, "texts", what, e)
            continue
        now = {record.text_sha(v) for v in variants}
        # each recorded hash has to reappear; one that disappeared indicates another file or another extractor
        found.add("texts", SAME if shas <= now else DIFF, what, "" if shas <= now else "the extracted text changed (file or extractor)")


# ---------------------------------------------------------------- reports

def _reports(src: Source, study: str, p, cfg: dict, rep: record.Replay, tmp: Path, found: Results) -> None:
    rep.prefer = _linked(src.con, "survey")
    original = src.outputs
    if not (original / "flow.md").is_file():
        found.add("reports", UNKNOWN, "reports", "no report was generated yet")
        return
    base = tmp / "reports"
    out = protocol.folder(base, study)
    for name in ("outline.json", "facets.json", "protocol.json", "keywords.json"):
        if (original / name).is_file():
            shutil.copy2(original / name, out / name)
    con = _workspace(src, tmp / "reports.db")
    quiet = lambda *a: None  # noqa: E731
    steps = [("flow", lambda: flow.write_flow(con, base, study, p))]
    if (original / "mapping.md").is_file():
        steps.append(("mapping", lambda: mapping.report(
            con, base, study, p, _report_models(src.con, study, "mapping", {"C": cfg.get("advisor")}), quiet)))
    if (original / "slr.md").is_file() or (original / "review.md").is_file():
        steps.append(("slr", lambda: slr.report(
            con, base, study, p, {"models": _report_models(src.con, study, "slr", cfg)}, quiet, True)))
    if (original / "citations.md").is_file() and len(steps) == 1:
        steps.append(("citations", lambda: citations.build(con, base, study, p, quiet)))
    produced: set[str] = set()
    failed = []
    for name, step in steps:
        try:
            step()
        except (Exception, SystemExit) as e:  # noqa: BLE001
            _miss(found, "reports", name, e)
            failed.append(name)
        produced |= {f.relative_to(out).as_posix() for d in (out, out / "figures") if d.is_dir() for f in d.iterdir()
                     if f.suffix in (".md", ".csv", ".svg", ".bib", ".graphml")}
    for name in sorted(produced):
        stored = slr.document(original) if name == "review.md" else name
        if (original / stored).is_file():
            same = _text(original / stored) == _text(out / name)
            found.add("reports", SAME if same else DIFF, name,
                      "" if same else "differs (changed study, edited file or other tool version)")
        elif not failed and name != "report.md":  # studies prior to the single report do not have it
            found.add("reports", DIFF, name, "generated now, but not among the study outputs")
    con.close()


def _text(path: Path) -> bytes:
    """Reports written before the name change cite the tool as lit-review: it is not a difference of the study."""
    return path.read_bytes().replace(names.OLD.encode(), b"litsynth").replace(b"slr.md", b"review.md")


# ---------------------------------------------------------------- execution

@contextlib.contextmanager
def _environment(config: dict):
    """The embedding model of the study, without touching what was already in the environment afterwards."""
    previous = os.environ.get("EMBED_MODEL")
    if config.get("embedding", {}).get("model"):
        os.environ["EMBED_MODEL"] = embedding_settings(config["embedding"])[1]  # "builtin" and "openai:x" become the name used
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("EMBED_MODEL", None)
        else:
            os.environ["EMBED_MODEL"] = previous


def run(con, root: Path, study: str, given: Path | None = None, say=print) -> Path:
    found = Results()
    with tempfile.TemporaryDirectory(prefix="litsynth-replay-") as name:
        tmp = Path(name)
        with _opened(con, root, study, given, tmp, found) as src:
            p = protocol.require(src.con, study)
            try:
                config = tomllib.loads(src.config.read_text()) if src.config.is_file() else {}
            except tomllib.TOMLDecodeError as e:
                obs.error("study.replay.config", e)
                raise SystemExit(f"litsynth: invalid {src.config}: {e}") from e
            cfg = config.get("models", {})
            models = {"A": cfg.get("candidate"), "B": cfg.get("reviewer"), "C": cfg.get("advisor")}
            rep = record.Replay(src.records)
            versions = sorted({x["tool"] for x in record.read_calls(src.records)}
                              | {x["tool"] for entries in rep.responses.values() for x in entries})
            with _environment(config), record.replaying(rep):
                steps = [("recorded responses", lambda: _responses(rep, found)),
                         ("searches", lambda: _search(src, study, rep, tmp, found)),
                         ("snowballing", lambda: _snowball(src, study, rep, tmp, found)),
                         ("graph lists", lambda: _citation_lists(src, study, rep, found)),
                         ("decisions", lambda: _decisions(src, study, found)),
                         ("priority selection", lambda: _priorities(src, study, found)),
                         ("classification, quality and extraction", lambda: _answers(src, study, p, models, rep, tmp, found)),
                         ("texts", lambda: _texts(src, found)),
                         ("reports", lambda: _reports(src, study, p, cfg, rep, tmp, found))]
                for label, step in steps:
                    say(f"  checking: {label}")
                    rep.prefer = set()
                    step()
        digest = hashlib.sha256(given.read_bytes()).hexdigest() if given else ""
    path = _write(root, study, given, digest, versions, found)
    for stage in LABEL:
        t = found.totals(stage)
        if t:
            say(f"  {stage}: {t[SAME]} same, {t[DIFF]} different, {t[UNKNOWN]} not verifiable")
    return path.with_suffix(".html")


def _write(root: Path, study: str, given: Path | None, digest: str, versions: list[str], found: Results) -> Path:
    different = sum(s == DIFF for _, s, _, _ in found.rows)
    unknown = sum(s == UNKNOWN for _, s, _, _ in found.rows)
    verdict = ("**Differences were found.**" if different else
               "No difference was found, but parts could not be verified." if unknown else "Everything checked is the same.")
    L = [f"# Replay: {study}", "", f"> {verdict} Nothing was requested from the databases or from the models.", "",
         f"Source: {'package ' + esc(given.name) + ' (SHA-256 ' + digest + ')' if given else 'the project itself'}. "
         f"Tool now: {esc(record.tool_version())}; tool versions in the records: {', '.join(map(esc, versions)) or 'none'}.", "",
         "| Check | Same | Different | Not verifiable |", "|---|---|---|---|"]
    for stage, label in LABEL.items():
        t = found.totals(stage)
        L.append(f"| {label} | {t[SAME]} | {t[DIFF]} | {t[UNKNOWN]} |" if t else f"| {label} | — | — | — |")
    L += ["", "“—”: nothing to check. A replay checks that the recorded material leads to the stored results. It does not show that "
          "running the study again would give them, nor that they are right.", ""]
    for status, title in ((DIFF, "Differences"), (UNKNOWN, "Not verifiable")):
        rows = [r for r in found.rows if r[1] == status]
        if rows:
            L += [f"## {title}", "", "| Check | What | Detail |", "|---|---|---|",
                  *(f"| {stage} | {esc(what)} | {esc(detail)} |" for stage, _, what, detail in rows[:SHOWN]), ""]
            if len(rows) > SHOWN:
                L += [f"{len(rows) - SHOWN} more are not listed.", ""]
    path = protocol.folder(root, study) / "replay.md"
    path.write_text("\n".join(L))
    report_html.write(path)
    obs.event("study_replay", path=str(path), different=different, unverifiable=unknown, checks=len(found.rows))
    return path
