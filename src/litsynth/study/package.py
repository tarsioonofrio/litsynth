"""`study package`: an archivable zip of the study, with database, database responses, model calls, outputs, manifest and hashes."""
import hashlib
import json
import re
import platform
import sqlite3
import tempfile
import time
import tomllib
import zipfile
from collections import Counter
from importlib import metadata
from pathlib import Path

from .. import names, obs, record
from .protocol import folder

TRACED = ("decisions", "answers", "survey")
WARNINGS = [
    "The package holds the whole project database and every recorded model call and database response: other studies of the "
    "project, the chat with the Advisor and excerpts or full text of the papers sent to the models. Check licences and personal "
    "content before sharing it.",
    "The terms of the databases (Scopus in particular) may forbid redistributing their raw responses and abstracts: check them "
    "before a public deposit.",
    "Calling the models again is not expected to reproduce the answers; the package preserves what was answered.",
    "Search results can change in the databases; the retrieved records are the ones in the database copy.",
]


def _protocols(con, table: str, study: str) -> list[dict]:
    return [{"version": r["version"], "ts": r["ts"], "reason": r["reason"], "sha256": hashlib.sha256(r["json"].encode()).hexdigest()}
            for r in con.execute(f"SELECT * FROM {table} WHERE study=? ORDER BY version", (study,))]


def _traceability(con, study: str, calls: list[dict]) -> dict:
    """How many rows point to the calls that produced them, and whether those calls are in the record."""
    known = {c["id"] for c in calls}
    out, missing = {}, set()
    for table in TRACED:
        where, args = ("", ()) if table == "survey" else (" WHERE study=?", (study,))
        rows = [r[0] for r in con.execute(f"SELECT calls FROM {table}{where}", args)]
        for value in rows:
            missing |= set(json.loads(value)) - known if value else set()
        out[table] = {"rows": len(rows), "linked_to_calls": sum(bool(v) for v in rows)}
    return {"tables": out, "calls_referenced_but_not_recorded": sorted(missing),
            "note": "Rows without a call were decided by code (agreement between the two assessors) or written by an older version."}


def _pdfs(con, root: Path) -> list[dict]:
    out = []
    for r in con.execute("SELECT candidate_id, path, source, sha256, ts FROM pdfs WHERE status='ok' ORDER BY candidate_id"):
        path = Path(r["path"]) if Path(r["path"]).is_absolute() else root / r["path"]
        now = record.sha256(path) if path.is_file() else None
        out.append({"candidate_id": r["candidate_id"], "file": path.name, "source": r["source"], "sha256": r["sha256"] or now,
                    "obtained": r["ts"], "present": now is not None, "unchanged": None if not (now and r["sha256"]) else now == r["sha256"]})
    return out


def _dependencies() -> dict[str, str]:
    """Versions of the libraries in use (the PDF extractor, for example, changes the text the model reads)."""
    out = {}
    for installed in ("litsynth", names.OLD):  # installation made before the name change
        try:
            wanted = metadata.requires(installed) or []
            break
        except metadata.PackageNotFoundError as e:
            missing = e
    else:
        obs.error("study.package.dependencies", missing)
        return out
    for requirement in wanted:
        name = re.match(r"[A-Za-z0-9._-]+", requirement).group(0)
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = "not installed"
    return dict(sorted(out.items()))


def _recorded(con, root: Path, study: str) -> dict:
    """Saved database responses and embeddings, and how many queries point to their responses."""
    responses = record.read_lines(record.responses_path(root))
    linked = {}
    for table in ("query_runs", "snow_runs", "cite_runs"):
        where = " AND parent_id IS NOT NULL" if table == "snow_runs" else ""
        rows = [r[0] for r in con.execute(f"SELECT responses FROM {table} WHERE study=? AND complete=1{where}", (study,))]
        linked[table] = {"rows": len(rows), "linked_to_responses": sum(bool(v) for v in rows)}
    vectors = record.read_lines(record.embeddings_path(root))
    return {"database_responses": {"total": len(responses), "by_source": dict(sorted(Counter(x["source"] for x in responses).items())),
                                   "redacted": sum(bool(x.get("redacted")) for x in responses),
                                   "first": responses[0]["ts"] if responses else None, "last": responses[-1]["ts"] if responses else None,
                                   "runs": linked},
            "embeddings": {"vectors": len(vectors), "models": sorted({f"{x['model']} {x.get('revision', '')}".strip() for x in vectors})},
            "extracted_texts": record.read_lines(record.texts_path(root))}


PUBLISHER_RESPONSES_LEFT_OUT = ("Raw IEEE Xplore and ACM Digital Library search-page/API responses were left out of this package. "
                                "The database still contains the bibliographic records used in the study, but replay cannot re-run those searches.")


def _without_publishers(root: Path) -> tuple[set[Path], str]:
    """(publisher response files that stay out of the package, the index of responses without them)."""
    entries = record.read_lines(record.responses_path(root))
    out = [x for x in entries if x.get("source") in ("ieee", "acm") and x.get("method") != "FILE"]
    if not out:
        return set(), ""
    kept = [x for x in entries if not (x.get("source") in ("ieee", "acm") and x.get("method") != "FILE")]
    shared = {x.get("sha256") for x in kept}
    bodies = {record.body_path(root, x["sha256"]) for x in out if x.get("sha256") and x["sha256"] not in shared}
    lines = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in kept)
    return bodies | {record.responses_path(root)}, lines


def build(con, root: Path, study: str, with_pdfs: bool = False, say=print) -> Path:
    if not con.execute("SELECT 1 FROM protocols WHERE study=?", (study,)).fetchone():
        raise SystemExit(f"litsynth: the study '{study}' has no approved protocol; there is nothing to archive.")
    toml = names.config(root)
    config = toml.read_text() if toml.exists() else ""
    try:
        models = tomllib.loads(config).get("models", {})
    except tomllib.TOMLDecodeError as e:
        obs.error("study.package.config", e)
        raise SystemExit(f"litsynth: invalid {toml}: {e}") from e
    out = root / "outputs" / "packages"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path, n = out / f"{study}-{stamp}.zip", 1
    while path.exists():  # a package never replaces another
        n += 1
        path = out / f"{study}-{stamp}-{n}.zip"
    calls = record.read_calls(root)
    sums: dict[str, str] = {}
    partial = path.with_suffix(".zip.part")
    with tempfile.TemporaryDirectory(prefix="litsynth-package-") as tmp, zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as z:
        def add(source: Path, name: str) -> None:
            data = source.read_bytes()
            sums[name] = hashlib.sha256(data).hexdigest()
            z.writestr(name, data)

        def add_text(text: str, name: str) -> None:
            sums[name] = hashlib.sha256(text.encode()).hexdigest()
            z.writestr(name, text)

        copy = Path(tmp) / names.database(root).name
        target = sqlite3.connect(copy)
        try:
            con.backup(target)  # consistent copy even with the database in use
        finally:
            target.close()
        add(copy, copy.name)
        left_out, kept_lines = _without_publishers(root)
        for p in sorted((root / "record").rglob("*")):
            if p == record.responses_path(root) and left_out:
                add_text(kept_lines, p.relative_to(root).as_posix())
            elif p.is_file() and p.suffix != ".part" and p not in left_out:
                add(p, p.relative_to(root).as_posix())
        for p in sorted(folder(root, study).rglob("*")):
            if p.is_file():
                add(p, f"outputs/{study}/{p.relative_to(folder(root, study)).as_posix()}")
        if config:
            add_text(obs.redact(config), toml.name)
        pdfs = _pdfs(con, root)
        if with_pdfs:
            for r in con.execute("SELECT candidate_id, path FROM pdfs WHERE status='ok'"):
                p = Path(r["path"]) if Path(r["path"]).is_absolute() else root / r["path"]
                # the arXiv HTML beside the PDF is the text the models read
                for q in (p, p.with_suffix(".html"), p.with_suffix(".nohtml")):
                    if q.is_file():
                        add(q, f"pdfs/{r['candidate_id']}/{q.name}")
        history = con.execute("SELECT min(ts), count(*) FROM history").fetchone()
        manifest = {
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "study": study,
            "tool": {"litsynth": record.tool_version(), "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                     "platform": platform.platform()},
            "dependencies": _dependencies(),
            "tool_versions_in_calls": sorted({c["tool"] for c in calls}),
            "configured_models": models,
            "protocols": _protocols(con, "protocols", study), "classification_schemes": _protocols(con, "schemes", study),
            "calls": {"total": len(calls), "failed": sum("error" in c for c in calls),
                      "by_model": dict(sorted(Counter(c["model"] for c in calls).items())),
                      "models_reported_by_providers": sorted({m for c in calls for m in c.get("model_reported", [])}),
                      "cli_versions": sorted({c["cli"] for c in calls if c.get("cli")}),
                      "first": calls[0]["ts"] if calls else None, "last": calls[-1]["ts"] if calls else None},
            "traceability": _traceability(con, study, calls), **_recorded(con, root, study),
            "history": {"since_utc": history[0], "rows": history[1]},
            "pdfs_included": with_pdfs, "pdfs": pdfs, "warnings": WARNINGS + ([PUBLISHER_RESPONSES_LEFT_OUT] if left_out else []),
            "files": [{"path": k, "sha256": v} for k, v in sorted(sums.items())],
        }
        add_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "manifest.json")
        z.writestr("SHA256SUMS", "".join(f"{v}  {k}\n" for k, v in sorted(sums.items())))
    partial.replace(path)
    obs.event("study_package", path=str(path), files=len(sums), calls=len(calls), sha256=record.sha256(path))
    missing = manifest["traceability"]["calls_referenced_but_not_recorded"]
    changed = [x["candidate_id"] for x in pdfs if x["unchanged"] is False or not x["present"]]
    say(f"  {len(sums)} files, {len(calls)} model calls, {manifest['database_responses']['total']} database responses")
    if left_out:
        say(f"  {PUBLISHER_RESPONSES_LEFT_OUT}")
    old = [t for t, v in manifest["database_responses"]["runs"].items() if v["linked_to_responses"] < v["rows"]]
    if old:
        say(f"  WARNING: there are queries without the saved response ({', '.join(old)}): made with an earlier version")
    if not calls:
        say("  WARNING: there are no recorded calls (study made with an earlier version); the package brings no prompts or responses")
    if missing:
        say(f"  WARNING: {len(missing)} calls cited in the database are not in the record")
    if changed:
        say(f"  WARNING: PDFs missing or changed since the download (ids): {changed[:20]}")
    say(f"  SHA-256 of the package (keep it separately): {record.sha256(path)}")
    say("  It contains the whole project database, the chat, excerpts of the articles and database responses: check licenses before sharing.")
    return path
