"""What the Advisor may see about the collection, all computed by the code (no model): is an article in the base, where each
record came from and which topics the overview found. Titles and topic names come from databases and abstracts, so they are
untrusted data: short, one line, and the Advisor only proposes changes that the person confirms."""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..tools.search.common import norm_doi, norm_title
from . import protocol, search

SHOW = 8  # at most this many matches
CUT = 120  # characters of a title or topic name
_ARXIV = re.compile(r"(?:arxiv:|arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")


def clean(text: str | None, cut: int = CUT) -> str:
    one = _CTRL.sub(" ", text or "").strip()
    return one if len(one) <= cut else one[:cut - 1] + "…"


def _matches(con, query: str) -> list:
    q = query.strip()
    if doi := norm_doi(q):
        if doi.startswith("10."):
            return con.execute("SELECT * FROM candidates WHERE lower(doi)=?", (doi,)).fetchall()
    if (m := _ARXIV.fullmatch(q)) or re.search(r"arxiv", q, re.I):
        found = _ARXIV.search(q)
        if found:
            return con.execute("SELECT * FROM candidates WHERE arxiv_id=? OR arxiv_id LIKE ?", (found[1], found[1] + "v%")).fetchall()
    words = set(norm_title(q).split())
    if not words:
        return []
    scored = []
    for r in con.execute("SELECT * FROM candidates"):
        title = set(norm_title(r["title"]).split())
        if title and (hit := len(words & title)) >= max(2, int(0.8 * len(words))):
            scored.append((hit / max(len(words), len(title)), r))
    return [r for _, r in sorted(scored, key=lambda x: -x[0])]


def _found_by(con, study: str, cid: int) -> list[str]:
    by = [r[0] for r in con.execute("SELECT DISTINCT q.source FROM hits h JOIN query_runs q ON q.id=h.run_id "
                                    "WHERE q.study=? AND h.candidate_id=?", (study, cid))]
    if con.execute("SELECT 1 FROM snow_links l JOIN snow_runs s ON s.id=l.run_id WHERE s.study=? AND l.candidate_id=? LIMIT 1",
                   (study, cid)).fetchone():
        by.append("snowballing")
    return sorted(by)


def find(con, study: str, query: str) -> list[str]:
    """Is it in the base? Where did it come from and what became of it. Says so when it is not (no guessing)."""
    if not query.strip():
        return ["Give a title, a DOI or an arXiv identifier."]
    rows = _matches(con, query)
    if not rows:
        return [f"Not found in the collection: \"{clean(query, 80)}\". It was not returned by the searches (or the title differs a lot); "
                "a seed can be added with `study set known_papers.+ TITLE`."]
    out = [f"{len(rows)} match(es) in the collection" + (f" (showing {SHOW})" if len(rows) > SHOW else "") + ":"]
    for r in rows[:SHOW]:
        by = _found_by(con, study, r["id"])
        title = {d["phase"]: d["decision"] for d in con.execute(
            "SELECT phase, decision FROM decisions WHERE study=? AND candidate_id=? AND role='final'", (study, r["id"]))}
        pdf = con.execute("SELECT status FROM pdfs WHERE candidate_id=?", (r["id"],)).fetchone()
        out.append(f"  - {clean(r['title'])} ({r['year'] or 'year unknown'}; DOI {r['doi'] or '-'}; arXiv {r['arxiv_id'] or '-'})")
        out.append("    found by: " + (", ".join(by) if by else "none of this study's searches")
                   + "; title/abstract: " + title.get("title", "not screened")
                   + "; full text: " + title.get("fulltext", "not screened")
                   + "; PDF: " + (pdf[0] if pdf else "none"))
    return out


def sources(con, study: str, p) -> list[str]:
    """How many unique records each source returned, and how many came from more than one."""
    per: dict[int, set[str]] = {}
    for run in search.runs(con, study, p):
        for (cid,) in con.execute("SELECT candidate_id FROM hits WHERE run_id=?", (run["id"],)):
            per.setdefault(cid, set()).add(run["source"])
    for r in search.records(con, study, p):
        if r["batch"] and r["id"] not in per:
            per[r["id"]] = {"snowballing"}
    if not per:
        return ["No records yet."]
    counts: dict[str, int] = {}
    for names in per.values():
        for n in names:
            counts[n] = counts.get(n, 0) + 1
    both = sum(len(n) > 1 for n in per.values())
    only = {n: sum(names == {n} for names in per.values()) for n in counts}
    return [f"{len(per)} unique records ({both} returned by more than one source):",
            *(f"  {n}: {c} (only this source: {only[n]})" for n, c in sorted(counts.items(), key=lambda x: -x[1]))]


def themes(root: Path, study: str, limit: int = 12) -> list[str]:
    """Topic names and sizes of the overview, as the person sees them in the report."""
    out = []
    for path in sorted((protocol.folder(root, study) / "figures").glob("landscape-*-map.json")):
        scope = path.stem.removeprefix("landscape-").removesuffix("-map")
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
            sizes: dict[int, int] = {}
            for *_, g in spec["points"]:
                sizes[g] = sizes.get(g, 0) + 1
            names = [f"{clean(name, 80)} [{sizes.get(g, 0)}]" for g, name in enumerate(spec["groups"])][:limit]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        out.append(f"Topics found in the {scope} set (names come from abstracts, program data): " + "; ".join(names))
    return out or ["No overview yet: the topics appear after the first search."]


def state(con, root: Path, study: str) -> list[str]:
    """What goes into the Advisor's state about the collection: origin of the records and the topics (code only)."""
    cur = protocol.latest(con, study)
    return [*(sources(con, study, cur[1]) if cur else []), *themes(root, study)]
