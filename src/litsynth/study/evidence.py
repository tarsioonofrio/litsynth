"""evidence.md/.html: what is behind each number in the reports (articles, decisions, answers and quotes).

The reports link each count to an anchor here; the anchors are built by the functions of this module. Everything comes from the database,
without a model. Titles, reasons and quotes are untrusted data: Markdown markup in them is escaped.
"""
import re
from pathlib import Path

from .. import report_html
from ..export import bibkey
from . import answers
from .protocol import Protocol, folder
from .screen import decisions, eligible, in_years, included
from .select import deferred
from .search import records, runs

FILE = "evidence.md"


def link(n, anchor: str) -> str:
    """The number, clickable when there is something to show."""
    return f"[{n}]({FILE}#{anchor})" if n else str(n)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "none"


def category_anchor(facet: int, category: int, year=None) -> str:
    return f"c{facet}-{category}" + (f"-y{year}" if year else "")


def cross_anchor(cross: int, row: int, col: int) -> str:
    return f"x{cross}-{row}-{col}"


def esc(text) -> str:
    return re.sub(r"([\\`*_\[\]<>|#$~])", r"\\\1", " ".join(str(text if text is not None else "").split()))


def _table(head: list[str], rows: list[list]) -> list[str]:
    if not rows:
        return ["None.", ""]
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(map(str, r)) + " |" for r in rows), ""]


def _papers(rows: list[dict], detailed: set[int], extra=lambda r: [], head: tuple = ()) -> list[str]:
    def name(r):
        key = esc(bibkey(r))
        return f"[{key}](#p{r['id']})" if r["id"] in detailed else key

    return _table(["Id", "Key", "Year", "Title", *head],
                  [[r["id"], name(r), r["year"] or "—", esc(r["title"]), *extra(r)] for r in rows])


def _section(title: str, anchor: str, body: list[str]) -> list[str]:
    return [f"### {title} {{#{anchor}}}", "", *body]


def _selection(con, study: str, p: Protocol, rows: list[dict], phases: dict, detailed: set[int]) -> list[str]:
    in_range = [r for r in rows if in_years(p, r["year"])]
    L = ["## Study selection", ""]
    done = runs(con, study, p)
    by_source: dict[str, set] = {}
    for run in done:
        by_source.setdefault(run["source"], set()).update(
            x[0] for x in con.execute("SELECT candidate_id FROM hits WHERE run_id=?", (run["id"],)))
    for source, ids in sorted(by_source.items()):
        L += _section(f"Unique records found in {esc(source)}", f"found-{slug(source)}",
                      _papers([r for r in rows if r["id"] in ids], detailed))
    L += _section("All unique records", "records", _papers(rows, detailed))
    L += _section("Outside the year range", "outside-years", _papers([r for r in rows if not in_years(p, r["year"])], detailed))
    L += _section("Without abstract", "no-abstract", _papers([r for r in in_range if not (r["abstract"] or "").strip()], detailed))
    for phase, label in (("title", "title and abstract"), ("fulltext", "full text")):
        d, ids = phases[phase]
        final = {c: d[c]["final"] for c in ids if "final" in d.get(c, {})}
        out = [r for r in rows if final.get(r["id"], {}).get("decision") == "exclude"]
        why = lambda r, f=final: [esc(f[r["id"]]["criterion"] or "not stated"), esc(f[r["id"]]["reason"])]  # noqa: E731
        L += _section(f"Excluded by {label}", f"excluded-{phase}", _papers(out, detailed, why, ("Criterion", "Reason")))
        for crit in sorted({final[r["id"]]["criterion"] or "not stated" for r in out}):
            L += _section(f"Excluded by {label}: {esc(crit)}", f"excluded-{phase}-{slug(crit)}",
                          _papers([r for r in out if (final[r["id"]]["criterion"] or "not stated") == crit], detailed, why,
                                  ("Criterion", "Reason")))
        if phase == "title":
            skip = deferred(con, study, p)
            unread = {c for c in skip if "final" not in phases["fulltext"][0].get(c, {})}
            if p.selection_limit:
                L += _section("Not prioritised", "not-prioritised", _papers([r for r in rows if r["id"] in skip], detailed))
            kept = [r for r in rows if final.get(r["id"], {}).get("decision") == "include" and r["id"] not in unread]
            from .mapping import abstract_only
            if abstract_only(con, study, p):
                continue
            L += _section("Included by title and abstract (full texts sought)", "included-title", _papers(kept, detailed))
            L += _section("Full texts not retrieved", "not-retrieved",
                          _papers([r for r in kept if r["id"] not in phases["fulltext"][1]], detailed))
    L += _section("Included studies", "included", _papers(included(con, study, p)[0], detailed))
    return L


def _classification(con, study: str, p: Protocol, detailed: set[int]) -> tuple[list[str], dict]:
    from . import mapping
    if "mapping" not in p.methods or not con.execute("SELECT 1 FROM schemes WHERE study=?", (study,)).fetchone():
        return [], {}
    s = mapping.scheme(con, study)
    data = answers.load(con, study, "classification", mapping.answer_version(con, study, p))
    papers = [r for r in mapping.mapped(con, study, p) if r["id"] in data]
    if not papers:
        return [], data
    c = mapping.counts(data, s, papers)
    detailed |= {r["id"] for r in papers}
    L = ["## Classification counts", ""]
    for y in c["year_list"]:
        L += _section(f"Studies from {y}", f"year-{y}", _papers([r for r in papers if r["year"] == y], detailed))

    def who(want, facet=None, value=None):
        found = [r for r in papers if want(c["per_paper"][r["id"]], r)]
        if facet is None:
            return _papers(found, detailed)

        def quotes(r):
            a = next((a for item, a in data[r["id"]].items()
                      if item.split(":", 1)[0] == facet and (a["value"] if a["verified"] else "unverified") == value), None)
            return [esc((a or {}).get("quote")), (a or {}).get("page") or "—"]

        return _papers(found, detailed, quotes, ("Quotation", "Page"))

    for i, f in enumerate(s.facets):
        for j, (category, n) in enumerate(c["facets"][f.name]):
            if not n:
                continue
            has = lambda v, r, f=f.name, x=category: x in v[f]  # noqa: E731
            L += _section(f"{esc(f.name)}: {esc(category)} ({n})", category_anchor(i, j), who(has, f.name, category))
            for y in c["year_list"]:
                if c["by_year"][f.name].get((category, y)):
                    L += _section(f"{esc(f.name)}: {esc(category)}, {y}", category_anchor(i, j, y),
                                  who(lambda v, r, has=has, y=y: has(v, r) and r["year"] == y, f.name, category))
    for k, ((a, b), cross) in enumerate(c["crosses"].items()):
        rows, cols = [x for x, _ in c["facets"][a]], [x for x, _ in c["facets"][b]]
        for i, x in enumerate(rows):
            for j, y in enumerate(cols):
                if cross.get((x, y)):
                    L += _section(f"{esc(a)} = {esc(x)} and {esc(b)} = {esc(y)}", cross_anchor(k, i, j),
                                  who(lambda v, r, a=a, b=b, x=x, y=y: x in v[a] and y in v[b]))
    return L, data


def build(con, root: Path, study: str, p: Protocol) -> Path:
    rows = records(con, study, p)
    crit = p.criteria_hash()
    phases = {ph: (decisions(con, study, ph, crit), {r["id"] for r in eligible(con, study, ph, p)}) for ph in ("title", "fulltext")}
    title, fulltext_ids = phases["title"][0], phases["fulltext"][1]
    detailed = {c for c, d in title.items() if d.get("final", {}).get("decision") == "include"} | fulltext_ids
    classified, classes = _classification(con, study, p, detailed)
    extra: list[tuple[str, str, dict, list[str]]] = []
    if "review" in p.methods:
        from .slr import versions
        v = versions(p)
        for kind, name, labels in (("quality", "Quality assessment", p.quality), ("extraction", "Data extraction", p.extraction)):
            extra.append((kind, name, answers.load(con, study, kind, v[kind]), labels))
        detailed |= {c for _, _, data, _ in extra for c in data}
    detailed &= {r["id"] for r in rows}

    L = [f"# Evidence: {study}", "", "What is behind each number of the reports: records, screening votes and answers, with the "
         "quotations the models gave. “Verified” means the quotation was located in the paper, not that the judgement is right.", ""]
    L += _selection(con, study, p, rows, phases, detailed) + classified + ["## Studies", ""]
    for r in rows:
        cid = r["id"]
        if cid not in detailed:
            continue
        ident = f"doi:{r['doi']}" if r["doi"] else f"arXiv:{r['arxiv_id']}" if r["arxiv_id"] else "no identifier"
        L += [f"### P{cid} {esc(bibkey(r))} {{#p{cid}}}", "", f"{esc(r['title'])} ({r['year'] or '—'}). {esc(r['venue'])} "
              f"{esc(ident)}. Found by: {esc(r['source'])}.", ""]
        votes = [[phase, d[cid][role]["role"], esc(d[cid][role]["model"]), d[cid][role]["decision"],
                  esc(d[cid][role]["criterion"]), esc(d[cid][role]["reason"]), esc(d[cid][role]["quote"]),
                  {1: "yes", 0: "no"}.get(d[cid][role]["quote_ok"], "—")]
                 for phase, (d, _) in phases.items() for role in ("A", "B", "final") if role in d.get(cid, {})]
        L += _table(["Phase", "Role", "Model", "Decision", "Criterion", "Reason", "Quotation", "Verified"], votes)
        if cid in classes:
            L += [f"#### Classification {{#p{cid}-classification}}", "", *_table(
                ["Item", "Quotation", "Page", "Verified", "Model"],
                [[esc(item), esc(a["quote"]), a["page"] or "—", "yes" if a["verified"] else "no", esc(a["model"])]
                 for item, a in classes[cid].items()])]
        for kind, name, data, labels in extra:
            if cid not in data:
                continue
            L += [f"#### {name} {{#p{cid}-{kind}}}", "", *_table(
                ["Item", "Answer", "Quotation", "Page", "Verified", "Note", "Model"],
                [[esc(f"{item}: {labels[int(item[1:]) - 1] if int(item[1:]) <= len(labels) else ''}"), esc(a["value"]), esc(a["quote"]),
                  a["page"] or "—", "yes" if a["verified"] else "no", esc(a["note"]), esc(a["model"])]
                 for item, a in sorted(data[cid].items(), key=lambda kv: int(kv[0][1:]))])]
    path = folder(root, study) / FILE
    path.write_text("\n".join(L) + "\n")
    report_html.write(path)
    return path
