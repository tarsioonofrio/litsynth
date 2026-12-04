"""Full search in the databases (queries sent exactly as approved) and abstracts of the candidates."""
import re
import time

import httpx

from .. import obs, record
from ..tools.search import arxiv, openalex, scopus, semanticscholar
from ..tools.search.common import add_candidates, cache_get, cache_put, norm_doi, norm_title
from . import manual
from .protocol import Protocol, Query, arxiv_ref
from .recovery import classify

ARXIV = "https://export.arxiv.org/api/query"
UA = {"User-Agent": "litsynth/0.1"}


class TooMany(RuntimeError):
    def __init__(self, total: int):
        super().__init__(f"{total} results, above the protocol limit")
        self.total = total


# ---------------------------------------------------------------- one page per database: (items, total, next position)

def _scopus(query: str, pos):
    r = scopus.request({"query": query, "view": "COMPLETE", "count": 25, "cursor": pos or "*"})
    if r.status_code in (401, 403):
        raise RuntimeError("Scopus: no access to the COMPLETE view (abstracts); check the key and the institutional proxy")
    r.raise_for_status()
    res = r.json()["search-results"]
    entries = [e for e in res.get("entry", []) if "error" not in e]
    nxt = (res.get("cursor") or {}).get("@next")
    return [scopus.item(e) for e in entries], int(res.get("opensearch:totalResults", 0)), nxt if entries else None


def _openalex_get(params: dict) -> dict:
    return openalex.get(params, timeout=60, headers=UA)


def _openalex(query: str, pos):
    d = _openalex_get({"filter": f"title_and_abstract.search:{query}", "per-page": 200, "cursor": pos or "*"})
    results = d.get("results", [])
    return [openalex.item(w) for w in results], int(d["meta"]["count"]), d["meta"].get("next_cursor") if results else None


def _arxiv(query: str, pos):
    start = pos or 0
    for attempt in range(4):  # the API sometimes returns an empty page in the middle of the results
        if attempt and not record.replay_now():
            time.sleep(3.0 * attempt)
        r = arxiv.get(ARXIV, {"search_query": query, "start": start, "max_results": 200, "sortBy": "submittedDate"}, timeout=90)
        r.raise_for_status()
        m = re.search(r"totalResults[^>]*>(\d+)<", r.text)
        if not m:
            raise RuntimeError("arXiv: response without totalResults")
        total, items = int(m.group(1)), arxiv.parse(r.text)
        if items or start >= total:
            break
    nxt = start + len(items)
    return items, total, nxt if items and nxt < total else None


PAGES = {"scopus": _scopus, "openalex": _openalex, "arxiv": _arxiv}


def count(q: Query) -> int:
    """Total results of the query (one call)."""
    return PAGES[q.source](q.query, None)[1]


def retrieve(q: Query, cache_dir, limit: int, ttl_days: float = 7, pilot: int = 0) -> tuple[list[dict], int]:
    """All results; `TooMany` instead of cutting silently. In pilot mode, only the first `pilot` (declared in the report)."""
    key = {"full": q.query} | ({"pilot": pilot} if pilot else {})
    hit = cache_get(cache_dir, f"{q.source}-full", key, ttl_days)
    if hit is not None:
        record.add_responses(hit.get("responses") or [])
        return hit["items"], hit["total"]
    items, pos, total = [], None, None
    with record.collect_responses() as got:
        while True:
            page, total, pos = PAGES[q.source](q.query, pos)
            if total > limit and not pilot:
                raise TooMany(total)
            items += page
            if pos is None or len(items) >= (min(total, pilot) if pilot else total):
                break
    if pilot:
        items = items[:pilot]
    if len(items) >= (min(total, pilot) if pilot else total):
        cache_put(cache_dir, f"{q.source}-full", key, {"items": items, "total": total, "responses": got})
    return items, total


def run_queries(con, cache_dir, study: str, p: Protocol, say=print, failures: list | None = None) -> dict:
    """`failures` (if given) receives one record per query that did not finish: source, query, type, total and message."""
    failures = [] if failures is None else failures
    done = failed = 0
    for q in p.queries:
        if con.execute("SELECT 1 FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 AND pilot=?",
                       (study, q.source, q.query, p.pilot)).fetchone():
            done += 1
            continue
        if q.source in manual.SOURCES:
            failed += 1
            say(f"  {q.source}: searched by you on {manual.NAMES[q.source]}, not imported yet (/auto guides you; or study import "
                f"{q.source} FILES --total N): {manual.search_url(q.source, q.query, p.year_from, p.year_to)}")
            failures.append({"source": q.source, "query": q.query, "kind": "manual", "message": "waiting for the export"})
            continue
        try:
            with record.collect_responses() as got:
                items, total = retrieve(q, cache_dir, p.max_per_query, pilot=p.pilot)
        except TooMany as e:
            failed += 1
            say(f"  {q.source}: {e.total} results > {p.max_per_query}; refine the query or increase max_per_query: {q.query}")
            failures.append({"source": q.source, "query": q.query, "kind": "too_many", "total": e.total, "message": str(e)})
            continue
        except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as e:
            failed += 1
            obs.error("study.search", e, source=q.source, query=q.query)
            say(f"  {q.source}: ERROR {type(e).__name__}: {str(e)[:200]}")
            failures.append({"source": q.source, "query": q.query, "kind": classify(e), "message": f"{type(e).__name__}: {e}"[:600]})
            continue
        ids: list[int] = []
        new, _ = add_candidates(con, items, ids)
        complete = len(items) >= (min(total, p.pilot) if p.pilot else total)
        run = con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot,responses) VALUES(?,?,?,?,?,?,?,?)",
                          (study, q.source, q.query, total, len(items), int(complete), p.pilot, record.dumped(got))).lastrowid
        con.executemany("INSERT OR IGNORE INTO hits(run_id,candidate_id) VALUES(?,?)", [(run, i) for i in ids])
        con.commit()
        done += complete
        failed += not complete
        say(f"  {q.source}: {len(items)}/{total} results, {new} new{'' if complete else ' (INCOMPLETE: run again)'}")
        if not complete:
            failures.append({"source": q.source, "query": q.query, "kind": "incomplete", "total": total,
                             "message": f"{len(items)} of {total}"})
    return {"complete_queries": done, "with_problem": failed}


def runs(con, study: str, p: Protocol) -> list:
    """Last complete run of each query of the current protocol."""
    out = []
    for q in p.queries:
        r = con.execute("SELECT * FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 AND pilot=? "
                        "ORDER BY id DESC LIMIT 1", (study, q.source, q.query, p.pilot)).fetchone()
        if r:
            out.append(r)
    return out


def records(con, study: str, p: Protocol) -> list:
    """Unique candidates of the study: queries of the current protocol and snowballing. `batch` = iteration in which it appeared (0 = databases)."""
    batch: dict[int, int] = {}
    ids = [r["id"] for r in runs(con, study, p)]
    if ids:
        marks = ",".join("?" * len(ids))
        batch = {r[0]: 0 for r in con.execute(f"SELECT candidate_id FROM hits WHERE run_id IN ({marks})", ids)}
    # snowballing: everything; in the other methods: only the articles cited by the user (initial set)
    only = "" if "snowballing" in p.methods else " AND s.direction='start'"
    for r in con.execute("SELECT l.candidate_id, min(s.iteration) FROM snow_links l JOIN snow_runs s ON s.id=l.run_id "
                         f"WHERE s.study=?{only} GROUP BY l.candidate_id", (study,)):
        batch.setdefault(r[0], r[1])
    return [dict(c) | {"batch": batch[c["id"]]} for c in con.execute("SELECT * FROM candidates ORDER BY id") if c["id"] in batch]


def known_found(con, study: str, p: Protocol) -> list[tuple[str, bool]]:
    ids = [r["id"] for r in runs(con, study, p)]
    found = {r[0] for r in con.execute(f"SELECT candidate_id FROM hits WHERE run_id IN ({','.join('?' * len(ids))})", ids)} if ids else set()
    rows = [r for r in records(con, study, p) if r["id"] in found] if ids else []
    dois = {norm_doi(r["doi"]) for r in rows if r["doi"]}
    titles = {norm_title(r["title"]) for r in rows}
    arxiv = {(r["arxiv_id"] or "").split("v")[0] for r in rows}
    # "found by the search" counts only what came from the queries (database round 0), not what the user informed
    return [(k, arxiv_ref(k) in arxiv if arxiv_ref(k) else norm_doi(k) in dois or norm_title(k) in titles) for k in p.known_papers]


# ---------------------------------------------------------------- resumos

def _by_scopus(dois: list[str]) -> dict[str, str]:
    r = scopus.request({"query": " OR ".join(f'DOI("{d}")' for d in dois), "view": "COMPLETE", "count": 25})
    r.raise_for_status()
    return {norm_doi(e.get("prism:doi")): e.get("dc:description") or ""
            for e in r.json()["search-results"].get("entry", []) if "error" not in e}


def _by_s2(dois: list[str]) -> dict[str, str]:
    r = semanticscholar._request("POST", "/paper/batch", params={"fields": "abstract"}, json={"ids": [f"DOI:{d}" for d in dois]})
    r.raise_for_status()
    return {d: (paper or {}).get("abstract") or "" for d, paper in zip(dois, r.json())}


def _by_openalex(dois: list[str]) -> dict[str, str]:
    d = _openalex_get({"filter": "doi:" + "|".join(dois), "per-page": 50})
    return {norm_doi(w.get("doi")): openalex._abstract(w.get("abstract_inverted_index")) for w in d.get("results", [])}


ABSTRACT_SOURCES = (("scopus", _by_scopus, 25), ("semanticscholar", _by_s2, 500), ("openalex", _by_openalex, 50))


def fill_abstracts(con, rows: list, say=print) -> dict:
    """Fills in the missing abstracts by DOI, source by source; what remains stays empty (and is reported)."""
    missing = {norm_doi(r["doi"]): r["id"] for r in rows
               if not (r["abstract"] or "").strip() and r["doi"] and not re.search(r'["|,()\s]', r["doi"])}
    got: dict[str, int] = {}
    for name, fn, size in ABSTRACT_SOURCES:
        dois = list(missing)
        for i in range(0, len(dois), size):
            part = dois[i:i + size]
            try:
                found = fn(part)
            except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as e:
                obs.error("study.abstracts", e, source=name, n=len(part))
                say(f"  abstracts ({name}): ERROR {type(e).__name__}: {str(e)[:160]}")
                break
            for doi, text in found.items():
                if text and doi in missing:
                    con.execute("UPDATE candidates SET abstract=? WHERE id=?", (text, missing.pop(doi)))
                    got[name] = got.get(name, 0) + 1
            con.commit()
        say(f"  abstracts via {name}: {got.get(name, 0)}; still without: {len(missing)}")
    ids = [r["id"] for r in rows]
    left = sum(not (con.execute("SELECT abstract FROM candidates WHERE id=?", (i,)).fetchone()[0] or "").strip() for i in ids)
    return {"fetched": got, "without_abstract": left, "total": len(ids)}
