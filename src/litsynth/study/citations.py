"""Citation graph among the included studies ("A cites B"), computed by the code, without a model.

Uses the snowballing lists and, for the included ones without them, fetches the references (same sources: Scopus first). These
lists are kept in their own tables (`cite_runs`, `cite_refs`) and do NOT add articles to the study.
"""
import csv
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .. import obs, record, report_html
from ..export import bibkey
from ..tools import clock
from ..tools.search.common import norm_doi, norm_title
from . import charts, snowball
from .protocol import Protocol, folder
from .screen import in_years, included
from .search import records

NAMES = {"scopus": "Scopus", "semanticscholar": "Semantic Scholar", "openalex": "OpenAlex"}
SHARED_MIN = 2  # an outside work shows up if cited by at least this many included ones
TOP = 20


# ---------------------------------------------------------------- coleta

def _rows(con, study: str, paper: int) -> list:
    """Complete responses about an article's references, from snowballing and from the graph's collection."""
    return [*con.execute("SELECT source, note FROM snow_runs WHERE study=? AND parent_id=? AND direction='backward' AND complete=1",
                         (study, paper)),
            *con.execute("SELECT source, note FROM cite_runs WHERE study=? AND paper_id=? AND complete=1", (study, paper))]


def has_list(con, study: str, paper: int) -> bool:
    return any(not r["note"] for r in _rows(con, study, paper))


def pending(con, study: str, paper: int) -> bool:
    """No list and there is still a source to query."""
    if has_list(con, study, paper):
        return False
    answered = {r["source"] for r in _rows(con, study, paper)}
    return not set(snowball.SOURCES) <= answered


def _record(con, study: str, paper: int, source: str, items: list, complete: bool, note: str = "",
            responses: list | None = None, asked: str | None = None) -> None:
    run = con.execute("INSERT INTO cite_runs(study,paper_id,source,found,complete,note,responses,input) VALUES(?,?,?,?,?,?,?,?)",
                      (study, paper, source, len(items), int(complete), note, record.dumped(responses or []), asked)).lastrowid
    con.executemany("INSERT INTO cite_refs(run_id,doi,arxiv_id,eid,title,year) VALUES(?,?,?,?,?,?)",
                    [(run, i.get("doi"), i.get("arxiv_id"), i.get("eid"), i.get("title") or "", i.get("year")) for i in items])
    con.commit()


def _ask(con, study: str, c: dict, name: str, fn, limit: int, say) -> str:
    """"ok", "none" (the source does not have the list) or "failed" (transient: stays pending)."""
    asked = snowball.lookup_input(c)
    try:
        with record.collect_responses() as got:
            items = snowball._retrying(fn, c, "backward", limit) if name == "scopus" else fn(c, "backward", limit)
    except snowball.NoAccess as e:
        obs.error("study.citations", e, source=name, candidate_id=c["id"])
        _record(con, study, c["id"], name, [], True, snowball.NO_ACCESS)
        return "none"
    except snowball.TooMany as e:
        _record(con, study, c["id"], name, [], True, str(e))
        return "none"
    except snowball.ERRORS as e:
        obs.error("study.citations", e, source=name, candidate_id=c["id"])
        _record(con, study, c["id"], name, [], False, f"{type(e).__name__}: {str(e)[:200]}")
        say(f"  #{c['id']} {name}: ERROR {type(e).__name__}: {str(e)[:120]}")
        return "failed"
    _record(con, study, c["id"], name, items or [], True, "" if items is not None else snowball.UNAVAILABLE, got, asked)
    return "ok" if items is not None else "none"


def collect(con, study: str, p: Protocol, papers: list[dict], say=print) -> None:
    todo = [c for c in papers if pending(con, study, c["id"])]
    if todo:
        say(f"  citation graph: fetching the references of {len(todo)} included studies")
    for n, c in enumerate(todo, 1):
        answered = {r["source"] for r in _rows(con, study, c["id"])}
        got = None
        for name, fn in snowball.primary().items():
            if name not in answered:
                got = _ask(con, study, c, name, fn, p.max_per_paper, say)
        if got not in ("ok", "failed"):  # a transient Scopus failure does not switch source
            for name, fn in snowball.SOURCES.items():
                if name not in answered:
                    _ask(con, study, c, name, fn, p.max_per_paper, say)
        if n % 10 == 0 or n == len(todo):
            say(f"  citation graph: {n}/{len(todo)}{clock.note(n, len(todo))}")


# ---------------------------------------------------------------- graph

def _keys(w: dict) -> list[tuple]:
    title = norm_title(w.get("title") or "")
    return [k for k in (("doi", norm_doi(w.get("doi"))), ("arxiv", (w.get("arxiv_id") or "").split("v")[0]),
                        ("eid", w.get("eid")), ("title", title if len(title) >= 12 else "")) if k[1]]


class _Works:
    """Joins the same work coming from different sources (DOI, arXiv, EID or equal title)."""

    def __init__(self):
        self.items: list[dict] = []
        self.index: dict[tuple, int] = {}

    def add(self, w: dict, paper: int | None = None) -> int:
        keys = _keys(w)
        found = next((self.index[k] for k in keys if k in self.index), None)
        if found is None:
            found = len(self.items)
            self.items.append({"title": w.get("title") or "", "year": w.get("year"), "doi": w.get("doi"), "paper": paper})
        item = self.items[found]
        for field in ("title", "year", "doi"):
            item[field] = item[field] or w.get(field)
        for k in keys:
            self.index.setdefault(k, found)
        return found


def graph(con, study: str, p: Protocol, papers: list[dict]) -> dict:
    works = _Works()
    node = {c["id"]: works.add(c, c["id"]) for c in papers}
    known = {r["id"]: dict(r) for r in con.execute("SELECT * FROM candidates")}
    cites: dict[tuple[int, int], set[str]] = {}

    def link(a: int, b: int, source: str) -> None:
        if a != b:
            cites.setdefault((a, b), set()).add(source)

    def work(candidate: int) -> int:
        return node[candidate] if candidate in node else works.add(known[candidate])

    for r in con.execute("SELECT s.parent_id, s.direction, s.source, l.candidate_id FROM snow_runs s JOIN snow_links l ON "
                         "l.run_id=s.id WHERE s.study=? AND s.note='' AND s.parent_id IS NOT NULL ORDER BY s.id, l.candidate_id",
                         (study,)).fetchall():
        parent, other = r["parent_id"], r["candidate_id"]
        if parent not in node or other not in known:
            continue
        if r["direction"] == "backward":
            link(node[parent], work(other), r["source"])
        elif other in node:  # citation received: only matters if the citing one was also included
            link(node[other], node[parent], r["source"])
    for r in con.execute("SELECT c.paper_id, c.source, f.* FROM cite_runs c JOIN cite_refs f ON f.run_id=c.id "
                         "WHERE c.study=? AND c.note='' AND c.complete=1 ORDER BY c.id", (study,)).fetchall():
        if r["paper_id"] in node:
            link(node[r["paper_id"]], works.add(dict(r)), r["source"])

    own = {node[c["id"]]: c for c in papers}
    edges = sorted((own[a]["id"], own[b]["id"], sorted(s)) for (a, b), s in cites.items() if a in own and b in own)
    nodes = []
    for c in papers:
        cid = c["id"]
        nodes.append({"id": cid, "key": bibkey(c), "title": c["title"], "year": c["year"], "doi": c["doi"],
                      "cited": sum(b == cid for _, b, _ in edges), "cites": sum(a == cid for a, _, _ in edges),
                      "listed": has_list(con, study, cid), "pending": pending(con, study, cid)})
    found = _Works()
    for r in records(con, study, p):
        found.add(r)
    outside: dict[int, set[int]] = {}
    for a, b in cites:
        if a in own and b not in own:
            outside.setdefault(b, set()).add(own[a]["id"])
    def status(w: dict) -> str:
        if any(k in found.index for k in _keys(w)):
            return "found, not included"
        return "not retrieved" if in_years(p, w["year"]) else "outside the year range"

    shared = [works.items[b] | {"citing": sorted(who), "status": status(works.items[b])}
              for b, who in outside.items() if len(who) >= SHARED_MIN]
    shared.sort(key=lambda w: (-len(w["citing"]), norm_title(w["title"])))
    sources = sorted({s for v in cites.values() for s in v})
    return {"nodes": nodes, "edges": edges, "outside": shared, "sources": sources}


# ---------------------------------------------------------------- arquivos

def _clean(s) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]", " ", str(s if s is not None else ""))


def _graphml(g: dict) -> bytes:
    root = ET.Element("graphml", xmlns="http://graphml.graphdrawing.org/xmlns")
    fields = (("label", "node", "string"), ("title", "node", "string"), ("year", "node", "int"), ("doi", "node", "string"),
              ("cited", "node", "int"), ("sources", "edge", "string"))
    for name, kind, kind_type in fields:
        ET.SubElement(root, "key", {"id": name, "for": kind, "attr.name": name, "attr.type": kind_type})
    top = ET.SubElement(root, "graph", edgedefault="directed")
    for n in g["nodes"]:
        node = ET.SubElement(top, "node", id=f"P{n['id']}")
        for name, value in (("label", n["key"]), ("title", n["title"]), ("year", n["year"]), ("doi", n["doi"]), ("cited", n["cited"])):
            if value not in (None, ""):
                ET.SubElement(node, "data", key=name).text = _clean(value)
    for a, b, sources in g["edges"]:
        edge = ET.SubElement(top, "edge", source=f"P{a}", target=f"P{b}")
        ET.SubElement(edge, "data", key="sources").text = ";".join(sources)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _cell(s, limit: int = 150) -> str:
    s = " ".join(_clean(s).split()).replace("|", "/")
    return s[:limit].rsplit(" ", 1)[0] + " …" if len(s) > limit else s


def _section(g: dict) -> list[str]:
    nodes = g["nodes"]
    if not nodes:
        return ["No included studies: there is no citation graph."]
    listed = sum(n["listed"] for n in nodes)
    waiting = sum(n["pending"] for n in nodes)
    isolated = sum(not n["cited"] and not n["cites"] and n["listed"] for n in nodes)
    lines = [f"Each arrow means “A cites B” between two of the {len(nodes)} included studies ({len(g['edges'])} links"
             + (f"; data from {', '.join(NAMES.get(s, s) for s in g['sources'])}" if g["sources"] else "") + "). "
             f"Reference lists were obtained for {listed} of {len(nodes)} studies"
             + (f"; {waiting} are pending because a source failed (run `litsynth study graph` to retry)" if waiting else "")
             + (f"; not available for {len(nodes) - listed - waiting}" if len(nodes) - listed - waiting else "")
             + f". {isolated} studies with a reference list have no link inside the set.", "",
             "A missing link does not prove that one study does not cite another: databases extract references incompletely. "
             "Counts are internal to this set, are not a measure of quality, and recent studies have had little time to be cited.", "",
             "![Citation graph](figures/citations.svg)", "",
             "The most cited studies are at the center and each ring outwards has fewer citations; the outermost rings hold "
             "studies that only cite others and studies with no link. The number in a circle (and its size) is the citations "
             "received inside the set; a dashed outline marks "
             "a study without a reference list. Files: [citations.graphml](citations.graphml), [citations.csv](citations.csv).", ""]
    top = [n for n in sorted(nodes, key=lambda n: (-n["cited"], n["key"])) if n["cited"]][:TOP]
    lines += ["### Most cited within the selection", ""]
    lines += (["| Key | Year | Title | Cited by | Cites |", "|---|---|---|---|---|",
               *(f"| {n['key']} | {n['year'] or '—'} | {_cell(n['title'])} | {n['cited']} | {n['cites']} |" for n in top), ""]
              if top else ["No included study cites another one in the collected lists.", ""])
    lines += ["### Works outside the selection cited by several included studies", ""]
    if not g["outside"]:
        return lines + [f"None cited by at least {SHARED_MIN} included studies."]
    lines += [f"Candidates for a manual check; the {min(TOP, len(g['outside']))} most cited of {len(g['outside'])} "
              "([citations-outside.csv](citations-outside.csv)).", "",
              "| Cited by | Year | Title | In this study's records |", "|---|---|---|---|",
              *(f"| {len(w['citing'])} | {w['year'] or '—'} | {_cell(w['title'])} | "
                f"{w['status']} |" for w in g["outside"][:TOP]), ""]
    return lines


def build(con, root: Path, study: str, p: Protocol, say=print) -> list[str]:
    """Collects what is missing, writes figure, GraphML, CSVs and citations.md/.html; returns the section's lines for the reports."""
    papers = included(con, study, p)[0]
    collect(con, study, p, papers, say)
    g = graph(con, study, p, papers)
    out = folder(root, study)
    (out / "figures").mkdir(exist_ok=True)
    (out / "figures" / "citations.svg").write_text(charts.citations(g["nodes"], g["edges"]))
    (out / "citations.graphml").write_bytes(_graphml(g))
    by = {n["id"]: n for n in g["nodes"]}
    with (out / "citations.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["citing_id", "citing_key", "citing_title", "cited_id", "cited_key", "cited_title", "sources"])
        w.writerows([a, by[a]["key"], by[a]["title"], b, by[b]["key"], by[b]["title"], ";".join(s)] for a, b, s in g["edges"])
    with (out / "citations-outside.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["cited_by", "title", "year", "doi", "status", "citing_ids"])
        w.writerows([len(x["citing"]), x["title"], x["year"], x["doi"], x["status"], ";".join(map(str, x["citing"]))]
                    for x in g["outside"])
    lines = _section(g)
    path = out / "citations.md"
    path.write_text("\n".join([f"# Citation graph: {study}", "", *([f"> **PILOT RUN:** only the first {p.pilot} results of each "
                    "query were retrieved. Not a valid review.", ""] if p.pilot else []), *lines]) + "\n")
    report_html.write(path)
    say(f"  citation graph: {len(g['nodes'])} studies, {len(g['edges'])} links")
    return lines
