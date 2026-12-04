"""`study stability PHASE`: repeats a sample with the models and measures how much the answers change.

Runs the same code as the step on a copy of the database in which the sample's answers were erased; the study is not changed.
The repetitions are kept in the `stability` table (and the calls in the record). It measures stability, not correctness.
"""
import json
import random
import sqlite3
import tempfile
import time
from itertools import combinations
from pathlib import Path

from .. import report_html
from ..db import connect
from . import answers, mapping, screen, slr
from .evidence import esc
from .protocol import Protocol, folder

PHASES = ("title", "fulltext", "classification", "quality", "extraction")
ROLE = {"A": "Candidate", "B": "Reviewer", "final": "final"}
SHOWN = 100


def copy_database(con, path: Path):
    target = sqlite3.connect(path)
    try:
        con.backup(target)
    finally:
        target.close()
    return connect(path)


def _version(con, study: str, p: Protocol, phase: str) -> str:
    if phase in screen.PHASES:
        return p.criteria_hash()
    return mapping.answer_version(con, study, p) if phase == "classification" else slr.versions(p)[phase]


def values(con, study: str, phase: str, version: str, ids: set[int]) -> dict[tuple, tuple]:
    """{(article, item, role): (value, quote checked, model, calls)} of the current answers."""
    out: dict[tuple, tuple] = {}
    if phase in screen.PHASES:
        for cid, by in screen.decisions(con, study, phase, version).items():
            if cid in ids:
                for role, d in by.items():
                    out[(cid, "decision", role)] = (d["decision"], d["quote_ok"], d["model"], d["calls"])
        return out
    grouped: dict[tuple, list] = {}
    for role in ("A", "B", "final"):
        for cid, rows in answers.load(con, study, phase, version, role).items():
            if cid in ids:
                for item, a in sorted(rows.items()):
                    # in classification the unit is the facet: the set of chosen categories
                    unit = item.split(":", 1)[0] if phase == "classification" else item
                    grouped.setdefault((cid, unit, role), []).append(a)
    for key, rows in grouped.items():
        out[key] = ("; ".join(sorted(str(a["value"]) for a in rows)), int(all(a["verified"] for a in rows)), rows[0]["model"],
                    rows[0]["calls"])
    return out


def _complete(con, study: str, p: Protocol, phase: str, version: str) -> list[int]:
    """The articles of the step; fails if it is not finished (the repetition would also judge the missing ones)."""
    if phase in screen.PHASES:
        ids = [r["id"] for r in screen.eligible(con, study, phase, p)]
        d = screen.decisions(con, study, phase, version)
        done = [c for c in ids if "final" in d.get(c, {})]
    else:
        screen.require_screened(con, study, p)
        chosen = mapping.mapped(con, study, p) if phase == "classification" else screen.included(con, study, p)[0]
        ids = [r["id"] for r in chosen]
        have = answers.load(con, study, phase, version)
        done = [c for c in ids if c in have]
    if not ids or len(done) < len(ids):
        raise SystemExit(f"litsynth: finish the step '{phase}' before measuring stability ({len(done)} of {len(ids)} articles).")
    return ids


def _again(con, study: str, p: Protocol, models: dict, phase: str, version: str, ids: list[int], workers: int, say) -> None:
    marks = ",".join("?" * len(ids))
    if phase in screen.PHASES:
        con.execute(f"DELETE FROM decisions WHERE study=? AND phase=? AND crit=? AND candidate_id IN ({marks})",
                    (study, phase, version, *ids))
    else:
        con.execute(f"DELETE FROM answers WHERE study=? AND kind=? AND version=? AND candidate_id IN ({marks})",
                    (study, phase, version, *ids))
    con.commit()
    if phase in screen.PHASES:
        screen.screen(con, study, p, phase, models, say, workers, True)
    elif phase == "classification":
        mapping.classify(con, study, p, models, say, workers)
    elif phase == "quality":
        slr.quality(con, study, p, models, say, workers, True)
    else:
        slr.extract(con, study, p, models, say, workers, True)


def run(con, root: Path, study: str, p: Protocol, models: dict, phase: str, runs: int = 2, sample: int = 20, say=print,
        workers: int = screen.WORKERS) -> Path:
    if runs < 1 or sample < 1:
        raise SystemExit("litsynth: --runs and --sample must be positive.")
    version = _version(con, study, p, phase)
    ids = _complete(con, study, p, phase, version)
    chosen = sorted(random.Random(p.seed).sample(ids, min(sample, len(ids))))
    experiment = time.strftime("%Y-%m-%d %H:%M:%S")
    while con.execute("SELECT 1 FROM stability WHERE study=? AND experiment=?", (study, experiment)).fetchone():
        experiment += "+"
    say(f"  stability of '{phase}': {len(chosen)} articles, {runs} repetitions with the models (the calls have a cost)")

    def keep(rep: int, got: dict) -> None:
        con.executemany(
            "INSERT INTO stability(study,experiment,phase,version,rep,candidate_id,item,role,value,verified,model,calls) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [(study, experiment, phase, version, rep, cid, item, role, *v) for (cid, item, role), v in sorted(got.items())])
        con.commit()

    keep(0, values(con, study, phase, version, set(chosen)))
    with tempfile.TemporaryDirectory(prefix="litsynth-stability-") as tmp:
        for rep in range(1, runs + 1):
            say(f"  repetition {rep} of {runs}")
            copy = copy_database(con, Path(tmp) / f"{rep}.db")
            try:
                _again(copy, study, p, models, phase, version, chosen, workers, say)
                keep(rep, values(copy, study, phase, version, set(chosen)))
            finally:
                copy.close()
    return report(con, root, study)


def summarize(rows: list) -> dict:
    """Per role: comparable units, equal in all runs, mean pairwise agreement and the ones that changed."""
    reps = sorted({r["rep"] for r in rows})
    units: dict[tuple, dict[int, str]] = {}
    for r in rows:
        units.setdefault((r["role"], r["candidate_id"], r["item"]), {})[r["rep"]] = r["value"]
    out: dict[str, dict] = {}
    for (role, cid, item), by in sorted(units.items()):
        s = out.setdefault(role, {"units": 0, "same": 0, "agree": 0, "pairs": 0, "missing": 0, "changed": []})
        if len(by) < len(reps):  # no answer in some run (failure, or a tie-break that happened in only one of them)
            s["missing"] += 1
        if len(by) < 2:
            continue
        got = [" ".join(str(v).lower().split()) for _, v in sorted(by.items())]
        pairs = list(combinations(got, 2))
        s["units"] += 1
        s["same"] += len(set(got)) == 1
        s["pairs"] += len(pairs)
        s["agree"] += sum(a == b for a, b in pairs)
        if len(set(got)) > 1:
            s["changed"].append((cid, item, [by.get(r, "—") for r in reps]))
    return out


def report(con, root: Path, study: str) -> Path:
    """Result of the last measurement of each step."""
    L = [f"# Stability of the model answers: {study}", "",
         "A sample of papers was judged again with the same step of the tool. Run 0 is the answer stored in the study. This "
         "measures how much repeated model calls change the result, **not** whether the answers are right.", ""]
    for phase in PHASES:
        last = con.execute("SELECT experiment FROM stability WHERE study=? AND phase=? ORDER BY id DESC LIMIT 1", (study, phase)).fetchone()
        if not last:
            continue
        rows = con.execute("SELECT * FROM stability WHERE study=? AND experiment=? AND phase=?", (study, last[0], phase)).fetchall()
        reps = sorted({r["rep"] for r in rows})
        models = {rep: sorted({r["model"] for r in rows if r["rep"] == rep and r["model"] and r["model"] != "acordo"}) for rep in reps}
        papers = len({r["candidate_id"] for r in rows})
        L += [f"## {phase}", "", f"Measured on {last[0]}: {papers} papers, {len(reps) - 1} new run(s). Models in run 0: "
              f"{', '.join(map(esc, models[0])) or '—'}; in the new runs: "
              f"{', '.join(map(esc, sorted({m for r in reps[1:] for m in models[r]}))) or '—'}.", ""]
        if phase == "title":
            L += ["Titles are judged in batches; the new batches hold only sampled papers, so their composition differs from run 0.", ""]
        if len(reps) < 2:
            L += ["No new run was completed.", ""]
            continue
        data = summarize(rows)
        L += ["| Role | Units compared | Identical in all runs | Mean pairwise agreement | Units missing in some run |",
              "|---|---|---|---|---|"]
        for role, s in data.items():
            L.append(f"| {ROLE.get(role, role)} | {s['units']} | "
                     + (f"{s['same']} ({s['same'] / s['units']:.0%}) | {s['agree'] / s['pairs']:.0%}" if s["units"] else "0 | —")
                     + f" | {s['missing']} |")
        L.append("")
        if phase == "extraction":
            L += ["Extracted values are free text: a different wording of the same fact counts as a change.", ""]
        changed = [(role, *c) for role, s in data.items() for c in s["changed"]]
        if changed:
            L += [f"### Units that changed ({phase})", "", "| Role | Paper | Item | " + " | ".join(f"Run {r}" for r in reps) + " |",
                  "|" + "---|" * (3 + len(reps)),
                  *(f"| {ROLE.get(role, role)} | [P{cid}](evidence.md#p{cid}) | {esc(item)} | " + " | ".join(esc(v)[:200].rstrip("\\") for v in got)
                    + " |" for role, cid, item, got in changed[:SHOWN]), ""]
            if len(changed) > SHOWN:
                L += [f"{len(changed) - SHOWN} more changed units are in the database (table `stability`).", ""]
    path = folder(root, study) / "stability.md"
    path.write_text("\n".join(L))
    report_html.write(path)
    return path
