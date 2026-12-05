"""report.md/.html: a single report of the study, with separate sections for the database search, the snowballing, the mapping
and the systematic review. The numbers are computed from the database; the text of the mapping and the review comes from each report."""
import re
from pathlib import Path

from .. import report_html
from .protocol import NO_HUMAN, Protocol, folder

from .screen import decisions, eligible, in_years, included
from .search import records, runs
from .select import deferred
from .slr import document
from .snowball import table

PENDING = "_Not completed yet._"


def counts(con, study: str, p: Protocol, ids: set[int]) -> list[str]:
    """Selection of the records from one origin (databases or snowballing)."""
    rows = [r for r in records(con, study, p) if r["id"] in ids]
    crit = p.criteria_hash()
    title, full = decisions(con, study, "title", crit), decisions(con, study, "fulltext", crit)
    inside = [r["id"] for r in rows if in_years(p, r["year"])]
    judged = {c: title[c]["final"]["decision"] for c in inside if "final" in title.get(c, {})}
    passed = {c for c, d in judged.items() if d == "include"}
    read = {c: full[c]["final"]["decision"] for c in passed if "final" in full.get(c, {})}
    unread = (deferred(con, study, p) & passed) - set(read)
    with_text = {r["id"] for r in eligible(con, study, "fulltext", p)}
    kept, phase = included(con, study, p)
    from .mapping import abstract_only
    if abstract_only(con, study, p):
        return ["| Step | Records |", "|---|---|", f"| Unique records | {len(rows)} |",
                f"| Outside the year range | {len(rows) - len(inside)} |",
                f"| Screened by title and abstract | {len(judged)} of {len(inside)} |",
                f"| Excluded by title and abstract | {len(judged) - len(passed)} |",
                "| Full texts | not sought: the mapping reads title and abstract |",
                f"| **Included by title and abstract** | {sum(r['id'] in ids for r in kept)} |", ""]
    final = sum(r["id"] in ids for r in kept) if phase == "fulltext" else 0
    left_out = sum(d == "include" for d in read.values()) - final  # passed the reading, outside the priority selection
    return ["| Step | Records |", "|---|---|", f"| Unique records | {len(rows)} |",
            f"| Outside the year range | {len(rows) - len(inside)} |",
            f"| Screened by title and abstract | {len(judged)} of {len(inside)} |",
            f"| Excluded by title and abstract | {len(judged) - len(passed)} |",
            *([f"| Not prioritised, not read | {len(unread)} |"] if p.selection_limit else []),
            f"| Full texts sought | {len(passed - unread)} |",
            f"| Full texts not retrieved | {len(passed - unread - with_text - set(read))} |",
            f"| Full texts assessed | {len(read)} |",
            f"| Excluded after full text | {sum(d == 'exclude' for d in read.values())} |",
            *([f"| Passed full text, not prioritised | {max(0, left_out)} |"] if p.selection_limit else []),
            f"| **Included** | {final} |", ""]


def _embed(path: Path) -> list[str]:
    """A stage's report inside a section: without its title and with headings one level lower."""
    if not path.is_file():
        return [PENDING, ""]
    out, code, titled = [], False, False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            code = not code
        if not code and (m := re.match(r"(#{1,6}) ", line)):
            if len(m.group(1)) == 1 and not titled:
                titled = True
                out.append(f"**{line[2:].strip()}**")
                continue
            line = "#" * min(6, len(m.group(1)) + 1) + line[len(m.group(1)):]
        out.append(line)
    return [*out, "", f"Standalone version: [{path.name}]({path.name}).", ""]


def _landscape(out: Path, scope: str) -> list[str]:
    name = f"landscape-{scope}.md"
    return [f"Years, themes, keywords, authors and most cited records: [landscape of this search]({name}).", ""] \
        if (out / name).is_file() else []


def build(con, root: Path, study: str, p: Protocol) -> Path:
    out = folder(root, study)
    rows = records(con, study, p)
    base = {r["id"] for r in rows if r["batch"] == 0}
    parts: list[tuple[str, str, list[str]]] = []
    if p.queries:
        done = runs(con, study, p)
        found = [f"| {r['source']} | `{r['query'].replace('|', '/')}` | {r['retrieved']} |" for r in done]
        parts.append(("Database search", "database-search",
                      [*(["| Source | Query | Retrieved |", "|---|---|---|", *found, ""] if found else [PENDING, ""]),
                       "Records from the database queries, including any start set given in the protocol.", "",
                       *_landscape(out, "base"),
                       *counts(con, study, p, base)]))
    if "snowballing" in p.methods:
        iterations = table(con, study, p)
        body = ["| Iteration | Papers expanded | References returned | Citations returned | New records | Included | Lists unavailable |",
                "|---|---|---|---|---|---|---|",
                *("| " + " | ".join(str(r[k]) for k in ("iteration", "expanded", "backward", "forward", "new", "included",
                                                        "unanswered")) + " |" for r in iterations), ""] if iterations else [PENDING, ""]
        added = {r["id"] for r in rows} - (base if p.queries else set())
        body += [*_landscape(out, "snowball"),
                 "Records added by snowballing (not returned by the database queries)." if p.queries else
                 "Start set (iteration 0) and the records reached from it.", "", *counts(con, study, p, added),
                 "Source of each expansion: see [flow.md](flow.md).", ""]
        parts.append(("Snowballing", "snowballing", body))
    if "mapping" in p.methods:
        parts.append(("Mapping study", "mapping-study", _embed(out / "mapping.md")))
    if "review" in p.methods:
        parts.append(("Systematic review", "systematic-review", _embed(out / document(out))))
    L = [f"# Study report: {study}", "",
         *([f"> **PILOT RUN:** only the first {p.pilot} results of each query were retrieved. Not a valid review.", ""] if p.pilot else []),
         *([] if p.human_check else [f"> {NO_HUMAN}", ""]), f"**Question:** {p.question}", "",
         "Each part is reported separately. Combined selection numbers: [flow.md](flow.md).", ""]
    for i, (title, anchor, body) in enumerate(parts, 1):
        L += [f"## {i}. {title} {{#{anchor}}}", "", *body]
    path = out / "report.md"
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    report_html.write(path)
    return path
