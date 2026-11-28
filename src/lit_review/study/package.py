"""`study package`: um zip arquivável do estudo, com banco, chamadas aos modelos, saídas, manifesto e hashes."""
import hashlib
import json
import platform
import sqlite3
import tempfile
import time
import tomllib
import zipfile
from collections import Counter
from pathlib import Path

from .. import obs, record
from .protocol import folder

TRACED = ("decisions", "answers", "survey")
WARNINGS = [
    "The package holds the whole project database and every recorded model call: other studies of the project, the chat with the "
    "Advisor and excerpts or full text of the papers sent to the models. Check licences and personal content before sharing it.",
    "Calling the models again is not expected to reproduce the answers; the package preserves what was answered.",
    "Search results can change in the databases; the retrieved records are the ones in the database copy.",
]


def _protocols(con, table: str, study: str) -> list[dict]:
    return [{"version": r["version"], "ts": r["ts"], "reason": r["reason"], "sha256": hashlib.sha256(r["json"].encode()).hexdigest()}
            for r in con.execute(f"SELECT * FROM {table} WHERE study=? ORDER BY version", (study,))]


def _traceability(con, study: str, calls: list[dict]) -> dict:
    """Quantas linhas apontam para as chamadas que as produziram, e se essas chamadas estão no registro."""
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


def build(con, root: Path, study: str, with_pdfs: bool = False, say=print) -> Path:
    if not con.execute("SELECT 1 FROM protocols WHERE study=?", (study,)).fetchone():
        raise SystemExit(f"lit-review: o estudo '{study}' não tem protocolo aprovado; não há o que arquivar.")
    toml = root / "lit-review.toml"
    config = toml.read_text() if toml.exists() else ""
    try:
        models = tomllib.loads(config).get("models", {})
    except tomllib.TOMLDecodeError as e:
        obs.error("study.package.config", e)
        raise SystemExit(f"lit-review: {toml} inválido: {e}") from e
    out = root / "outputs" / "packages"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path, n = out / f"{study}-{stamp}.zip", 1
    while path.exists():  # um pacote nunca substitui outro
        n += 1
        path = out / f"{study}-{stamp}-{n}.zip"
    calls = record.read_calls(root)
    sums: dict[str, str] = {}
    partial = path.with_suffix(".zip.part")
    with tempfile.TemporaryDirectory(prefix="lit-review-package-") as tmp, zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as z:
        def add(source: Path, name: str) -> None:
            data = source.read_bytes()
            sums[name] = hashlib.sha256(data).hexdigest()
            z.writestr(name, data)

        def add_text(text: str, name: str) -> None:
            sums[name] = hashlib.sha256(text.encode()).hexdigest()
            z.writestr(name, text)

        copy = Path(tmp) / "lit-review.db"
        target = sqlite3.connect(copy)
        try:
            con.backup(target)  # cópia consistente mesmo com o banco em uso
        finally:
            target.close()
        add(copy, "lit-review.db")
        if record.calls_path(root).exists():
            add(record.calls_path(root), "record/calls.jsonl")
        for p in sorted(folder(root, study).rglob("*")):
            if p.is_file():
                add(p, f"outputs/{study}/{p.relative_to(folder(root, study)).as_posix()}")
        if config:
            add_text(obs.redact(config), "lit-review.toml")
        pdfs = _pdfs(con, root)
        if with_pdfs:
            for r in con.execute("SELECT candidate_id, path FROM pdfs WHERE status='ok'"):
                p = Path(r["path"]) if Path(r["path"]).is_absolute() else root / r["path"]
                if p.is_file():
                    add(p, f"pdfs/{r['candidate_id']}-{p.name}")
        history = con.execute("SELECT min(ts), count(*) FROM history").fetchone()
        manifest = {
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "study": study,
            "tool": {"lit-review": record.tool_version(), "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                     "platform": platform.platform()},
            "tool_versions_in_calls": sorted({c["tool"] for c in calls}),
            "configured_models": models,
            "protocols": _protocols(con, "protocols", study), "classification_schemes": _protocols(con, "schemes", study),
            "calls": {"total": len(calls), "failed": sum("error" in c for c in calls),
                      "by_model": dict(sorted(Counter(c["model"] for c in calls).items())),
                      "models_reported_by_providers": sorted({m for c in calls for m in c.get("model_reported", [])}),
                      "cli_versions": sorted({c["cli"] for c in calls if c.get("cli")}),
                      "first": calls[0]["ts"] if calls else None, "last": calls[-1]["ts"] if calls else None},
            "traceability": _traceability(con, study, calls),
            "history": {"since_utc": history[0], "rows": history[1]},
            "pdfs_included": with_pdfs, "pdfs": pdfs, "warnings": WARNINGS,
            "files": [{"path": k, "sha256": v} for k, v in sorted(sums.items())],
        }
        add_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "manifest.json")
        z.writestr("SHA256SUMS", "".join(f"{v}  {k}\n" for k, v in sorted(sums.items())))
    partial.replace(path)
    obs.event("study_package", path=str(path), files=len(sums), calls=len(calls), sha256=record.sha256(path))
    missing = manifest["traceability"]["calls_referenced_but_not_recorded"]
    changed = [x["candidate_id"] for x in pdfs if x["unchanged"] is False or not x["present"]]
    say(f"  {len(sums)} arquivos, {len(calls)} chamadas a modelos")
    if not calls:
        say("  AVISO: não há chamadas registradas (estudo feito com uma versão anterior); o pacote não traz prompts nem respostas")
    if missing:
        say(f"  AVISO: {len(missing)} chamadas citadas no banco não estão no registro")
    if changed:
        say(f"  AVISO: PDFs ausentes ou alterados desde o download (ids): {changed[:20]}")
    say(f"  SHA-256 do pacote (guarde à parte): {record.sha256(path)}")
    say("  Contém o banco inteiro do projeto, o chat e trechos dos artigos: confira antes de compartilhar.")
    return path
