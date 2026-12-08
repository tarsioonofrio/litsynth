"""Who cites whom across the whole survey: reference lists fetched in batches (Semantic Scholar and OpenAlex), plus those the
snowballing and the included-studies graph already had. No models.

The lists are kept in `batch_refs`: they add no articles and do not change the selection. What a database did not answer is not saved and is
requested again next time.
"""
import json

import httpx

from .. import obs
from ..tools import clock
from ..tools.search import openalex, semanticscholar
from ..tools.search.common import norm_doi, throttle
from .citations import _keys, _Works

S2_BATCH, S2_LIMIT, OA_BATCH = 100, 9000, 50
FIELDS = "externalIds,references.externalIds,references.title,references.year"
NAMES = {"semanticscholar": "Semantic Scholar", "openalex": "OpenAlex"}


def _arxiv(row: dict) -> str:
    return (row.get("arxiv_id") or "").split("v")[0]


def semantic_scholar(rows: list[dict]) -> dict[int, dict | None]:
    """{id: list} (None: article not found). Splits the batch if the response gets too big or is refused."""
    ids = []
    for r in rows:
        doi = norm_doi(r.get("doi"))
        if doi or _arxiv(r):
            ids.append((r["id"], f"DOI:{doi}" if doi else f"ARXIV:{_arxiv(r)}"))
    if not ids:
        return {}

    def ask(part: list) -> dict:
        r = semanticscholar._request("POST", "/paper/batch", params={"fields": FIELDS}, json={"ids": [x for _, x in part]})
        if r.status_code == 400 and len(part) == 1:
            return {part[0][0]: None}
        if r.status_code != 400:
            r.raise_for_status()
        data = r.json() if r.status_code != 400 else None
        total = sum(len((p or {}).get("references") or []) for p in data or [])
        if len(part) > 1 and (data is None or total >= S2_LIMIT):  # the API cuts the references when they exceed a ceiling
            half = len(part) // 2
            return ask(part[:half]) | ask(part[half:])
        if not isinstance(data, list) or len(data) != len(part):
            raise RuntimeError(f"Semantic Scholar: unexpected batch response ({len(part)} IDs requested)")
        out = {}
        for (rid, _), paper in zip(part, data):
            if not paper:
                out[rid] = None
                continue
            refs = [{"doi": (x.get("externalIds") or {}).get("DOI"), "arxiv_id": (x.get("externalIds") or {}).get("ArXiv"),
                     "title": x.get("title") or "", "year": x.get("year")} for x in paper.get("references") or []]
            out[rid] = {"refs": refs}
        return out

    return ask(ids)


def open_alex(rows: list[dict]) -> dict[int, dict | None]:
    wanted: dict[str, int] = {}
    for r in rows:
        doi = norm_doi(r.get("doi")) or (f"10.48550/arxiv.{_arxiv(r)}".lower() if _arxiv(r) else "")
        if doi and not set(doi) & set("|,"):
            wanted[doi] = r["id"]
    if not wanted:
        return {}
    throttle("openalex", 0.2)
    data = openalex.get({"filter": "doi:" + "|".join(wanted), "select": "id,doi,referenced_works", "per-page": 100}, timeout=60)
    out: dict[int, dict | None] = {rid: None for rid in wanted.values()}
    for w in data.get("results", []):
        rid = wanted.get(norm_doi(w.get("doi")))
        if rid is not None:
            old = out[rid] or {"ids": [], "refs": []}
            out[rid] = {"ids": [*old["ids"], w["id"]], "refs": [*old["refs"], *(w.get("referenced_works") or [])]}
    return out


FETCH = {"semanticscholar": (semantic_scholar, S2_BATCH), "openalex": (open_alex, OA_BATCH)}
ERRORS = (httpx.HTTPError, RuntimeError, ValueError, KeyError)


def collect(con, rows: list[dict], say=print) -> list[str]:
    """Fetches what is missing. Returns warnings of the databases that failed."""
    problems = []
    for source, (fetch, size) in FETCH.items():
        done = {r[0] for r in con.execute("SELECT candidate_id FROM batch_refs WHERE source=?", (source,))}
        todo = [r for r in rows if r["id"] not in done]
        if not todo:
            continue
        say(f"  references of {len(todo)} records on {NAMES[source]}...")
        for i in range(0, len(todo), size):
            part = todo[i:i + size]
            try:
                got = fetch(part)
            except ERRORS as e:  # stops this database; what already came stays, and the rest is requested again later
                obs.error("study.refs", e, source=source, at=i)
                problems.append(f"{NAMES[source]}: stopped at {i} of {len(todo)} ({type(e).__name__}: {str(e)[:120]})")
                say(f"  {problems[-1]}")
                break
            con.executemany("INSERT OR REPLACE INTO batch_refs(candidate_id,source,data) VALUES(?,?,?)",
                            [(r["id"], source, json.dumps(got.get(r["id"]))) for r in part])
            con.commit()
            if (i // size + 1) % 5 == 0:
                say(f"  {NAMES[source]}: {min(i + size, len(todo))}/{len(todo)}{clock.note(min(i + size, len(todo)), len(todo))}")
    return problems


def network(con, study: str, rows: list[dict]) -> dict:
    """{edges: [(who cites, cited)], listed: ids with a list, outside: [(work, how many cite it)], sources}."""
    own = {r["id"] for r in rows}
    works = _Works()
    node = {r["id"]: works.add(r, r["id"]) for r in rows}
    record_of = {w: i for i, w in node.items()}
    edges: set[tuple[int, int]] = set()
    listed: set[int] = set()
    sources: set[str] = set()
    outside: dict[int, set[int]] = {}

    def cite(a: int, work: dict, source: str) -> None:
        listed.add(a)
        sources.add(source)
        at = works.add(work)
        b = record_of.get(at)
        if b is None:
            outside.setdefault(at, set()).add(a)
        elif b != a:
            edges.add((a, b))

    saved = {(r["candidate_id"], r["source"]): json.loads(r["data"]) for r in con.execute("SELECT * FROM batch_refs")
             if r["candidate_id"] in own}
    openalex_ids = {w: rid for (rid, source), data in saved.items() if source == "openalex" and data for w in data["ids"]}
    for (rid, source), data in sorted(saved.items()):
        if not data or not data["refs"]:
            continue
        if source == "openalex":  # identifiers only: they serve for links inside the set
            listed.add(rid)
            sources.add(source)
            edges.update((rid, openalex_ids[w]) for w in data["refs"] if w in openalex_ids and openalex_ids[w] != rid)
        else:
            for work in data["refs"]:
                if _keys(work):
                    cite(rid, work, source)
    for r in con.execute("SELECT c.paper_id, c.source, f.* FROM cite_runs c JOIN cite_refs f ON f.run_id=c.id "
                         "WHERE c.study=? AND c.note='' AND c.complete=1 ORDER BY c.id", (study,)).fetchall():
        if r["paper_id"] in own and _keys(dict(r)):
            cite(r["paper_id"], dict(r), r["source"])
    for r in con.execute("SELECT s.parent_id, s.direction, s.source, l.candidate_id FROM snow_runs s JOIN snow_links l ON "
                         "l.run_id=s.id WHERE s.study=? AND s.note='' AND s.parent_id IS NOT NULL", (study,)).fetchall():
        a, b = (r["parent_id"], r["candidate_id"]) if r["direction"] == "backward" else (r["candidate_id"], r["parent_id"])
        if a in own and b in own and a != b:
            edges.add((a, b))
            listed.add(a)
            sources.add(r["source"])
    shared = sorted(((works.items[w], len(who)) for w, who in outside.items() if len(who) > 1 and works.items[w]["title"]),
                    key=lambda x: (-x[1], x[0]["title"]))
    return {"edges": sorted(edges), "listed": listed, "outside": shared, "sources": sorted(sources)}
