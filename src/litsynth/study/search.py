"""Full search in the databases (queries sent exactly as approved) and abstracts of the candidates."""
import json
import re
import time

import httpx

from .. import obs, record
from ..tools.search import arxiv, crossref, dblp, ieee, openalex, publisher, scopus, semanticscholar
from ..tools.search.common import add_candidates, cache_get, cache_put, norm_doi, norm_title
from . import manual, ranked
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


def _dblp(query: str, pos):
    return dblp.page(query, pos)


def _semanticscholar(query: str, pos):
    token, got = pos or (None, 0)
    items, estimate, token = semanticscholar.search_page(query, token)
    got += len(items)
    if not token:  # the total of this search is approximate: the end of the pages says how many there are
        if estimate != got:
            obs.event("semanticscholar_total", estimate=estimate, retrieved=got)
        return items, got, None
    return items, max(estimate, got + 1), (token, got)


def _publisher_elsewhere(source: str, query: str, pos, databases: tuple[str, ...] | None = None):
    """Works of one publisher found in other databases, restricted to its DOI prefixes: one stream per database and prefix."""
    if pos is None:
        dbs = databases or manual.substitutes()
        streams = [(db, prefix, None) for db in dbs for prefix in manual.PREFIXES[source]]
    else:
        streams = pos["streams"]
    items, total, left = [], 0 if pos is None else pos["total"], []
    for db, prefix, cursor in streams:
        if db == "openalex":  # OpenAlex does not accept alternatives in this filter: one prefix at a time
            d = _openalex_get({"filter": f"title_and_abstract.search:{query},doi_starts_with:{prefix}", "per-page": 200,
                               "cursor": cursor or "*"})
            found = [openalex.item(w) for w in d.get("results", [])]
            count, nxt = int(d["meta"]["count"]), d["meta"].get("next_cursor") if found else None
        else:
            found, count, nxt = _scopus(f"TITLE-ABS-KEY({query}) AND DOI({prefix}*)", cursor)
        items += found
        if pos is None:
            total += count
        if nxt and found:
            left.append((db, prefix, nxt))
    return items, total, {"streams": left, "total": total} if left else None


def _ieee_api(query: str, pos):
    start = pos or 1
    items, total = ieee.page(query, start)
    nxt = start + len(items)
    return items, total, nxt if items and nxt <= total else None


def _ieee(query: str, pos):
    """Without a permission from the study, the websites are never read here."""
    return _ieee_api(query, pos) if manual.via("ieee") == "api" else _publisher_elsewhere("ieee", query, pos)


def _acm(query: str, pos):
    return _publisher_elsewhere("acm", query, pos)


PAGES = {"scopus": _scopus, "openalex": _openalex, "arxiv": _arxiv, "dblp": _dblp, "semanticscholar": _semanticscholar, "ieee": _ieee, "acm": _acm}


def count(q: Query, top: int = 1000, auto=()) -> int:
    """Total results of the query (one call); for a ranked database, at most how many works would be examined (no call)."""
    if q.source in ("ieee", "acm") and manual.via(q.source, auto) == "html_scrape":
        return publisher.page(q.source, q.query, None)[1]
    if q.source in ranked.SOURCES:
        n = len(ranked.searches(ranked.parse(q.query)))
        return n * ranked.depth(top, n)
    return PAGES[q.source](q.query, None)[1]


def retrieve_ranked(q: Query, cache_dir, top: int, ttl_days: float = 7) -> tuple[list[dict], int, dict]:
    """(items that satisfy the query among those examined, works matched by the largest search, what was examined)."""
    key = {"full": q.query, "top": top}
    hit = cache_get(cache_dir, f"{q.source}-ranked", key, ttl_days)
    if hit is not None:
        record.add_responses(hit.get("responses") or [])
        return hit["items"], hit["total"], hit["note"]
    tree = ranked.parse(q.query)
    texts, prefix = ranked.searches(tree), ranked.SOURCES[q.source][1]
    per = ranked.depth(top, len(texts))
    works: dict[str, dict] = {}
    total, exhaustive = 0, True
    with record.collect_responses() as got:
        for text in texts:
            seen = 0
            while seen < per:
                page, matched = crossref.page(text, seen, min(crossref.ROWS, per - seen), prefix, q.source)
                seen += len(page)
                for it in page:
                    works.setdefault(norm_doi(it["doi"]) or norm_title(it["title"]), it)
                if not page or seen >= matched:
                    break
            if seen < min(matched, per):
                raise RuntimeError(f"{q.source}: incomplete answer ({seen} of {min(matched, per)} for {text!r})")
            total, exhaustive = max(total, matched), exhaustive and seen >= matched
        found = list(works.values())
        _abstracts_of(found)
    items = [it for it in found if ranked.matches(tree, f"{it['title']} . {it['abstract']}")]
    note = {"searches": len(texts), "depth": per, "examined": len(found), "exhaustive": exhaustive,
            "without_abstract": sum(not it["abstract"].strip() for it in found)}
    cache_put(cache_dir, f"{q.source}-ranked", key, {"items": items, "total": total, "note": note, "responses": got})
    return items, total, note


def _abstracts_of(items: list[dict]) -> None:
    """Fills in, by DOI, the abstracts Crossref does not have, before the query is applied. OpenAlex must answer (otherwise
    the search fails and is repeated); Scopus and Semantic Scholar only add when they are available."""
    missing: dict[str, dict] = {}
    for it in items:
        doi = norm_doi(it["doi"])
        if not it["abstract"].strip() and doi and not re.search(r'["|,()\s]', doi):
            missing[doi] = it
    for name, fn, size in ABSTRACT_SOURCES:
        dois = list(missing)
        for i in range(0, len(dois), size):
            try:
                got = fn(dois[i:i + size])
            except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as e:
                obs.error("study.ranked.abstracts", e, source=name, n=len(dois[i:i + size]))
                if name == "openalex":
                    raise
                break
            for doi, abstract in got.items():
                if abstract and doi in missing:
                    missing.pop(doi)["abstract"] = abstract


def retrieve(q: Query, cache_dir, limit: int, ttl_days: float = 7, pilot: int = 0, page=None,
             how: str | None = None) -> tuple[list[dict], int]:
    """All results; `TooMany` instead of cutting silently. In pilot mode, only the first `pilot` (declared in the report)."""
    key = {"full": q.query} | ({"pilot": pilot} if pilot else {})
    if q.source in manual.SOURCES:  # a result obtained one way is never declared as obtained another way
        key["via"] = manual.method_note(q.source, how)
        if how == "html_scrape" and not page:  # the other ways are what PAGES does by itself
            page = recorded_page(q.source, how)
    hit = cache_get(cache_dir, f"{q.source}-full", key, ttl_days)
    if hit is not None:
        record.add_responses(hit.get("responses") or [])
        return hit["items"], hit["total"]
    items, pos, total = [], None, None
    with record.collect_responses() as got:
        while True:
            found, total, pos = (page or PAGES[q.source])(q.query, pos)
            if total > limit and not pilot:
                raise TooMany(total)
            items += found
            if pos is None or len(items) >= (min(total, pilot) if pilot else total):
                break
    if pilot:
        items = items[:pilot]
    if len(items) >= (min(total, pilot) if pilot else total):
        cache_put(cache_dir, f"{q.source}-full", key, {"items": items, "total": total, "responses": got})
    return items, total


def recorded_page(source: str, how: str, databases: list | None = None):
    """The page function of a publisher search done in this way (also as recorded, for the replay)."""
    if how == "other_db":
        return lambda query, pos: _publisher_elsewhere(source, query, pos, tuple(databases) if databases else None)
    if how == "html_scrape":
        return lambda query, pos: publisher.page(source, query, pos)
    if how == "api":
        return _ieee_api
    return PAGES[source]


def open_part(cache_dir, p: Protocol, q: Query) -> tuple[list[dict], dict]:
    """A publisher's works in the open databases, consulted before its own search (user decision, 05/12/2026). A failure does
    not stop the publisher's search: it is declared in the report."""
    info = {"databases": list(manual.substitutes()), "found": 0, "total": 0, "responses": []}
    with record.collect_responses() as got:
        try:
            items, total = retrieve(q, cache_dir, p.max_per_query, pilot=p.pilot, how="other_db",
                                    page=recorded_page(q.source, "other_db"))
        except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as e:
            obs.error("study.search.open", e, source=q.source, query=q.query)
            return [], info | {"failed": f"{type(e).__name__}: {e}"[:300]}
    return items, info | {"found": len(items), "total": total, "responses": list(dict.fromkeys(got))}


def open_only(con, cache_dir, study: str, p: Protocol, q: Query, say=print) -> bool:
    """The person does not run the publisher's search: the query is answered by the open databases alone, and declared so."""
    items, info = open_part(cache_dir, p, q)
    if info.get("failed"):
        say(f"  the open databases did not answer: {info['failed']}")
        return False
    ids: list[int] = []
    new, _ = add_candidates(con, items, ids)
    complete = len(items) >= (min(info["total"], p.pilot) if p.pilot else info["total"])
    run = con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot,responses,note) VALUES(?,?,?,?,?,?,?,?,?)",
                      (study, q.source, q.query, info["total"], len(items), int(complete), p.pilot, record.dumped(info["responses"]),
                       manual.method_note(q.source, "other_db"))).lastrowid
    con.executemany("INSERT OR IGNORE INTO hits(run_id,candidate_id) VALUES(?,?)", [(run, i) for i in ids])
    con.commit()
    say(f"  {q.source}: {len(items)} from the open databases, {new} new; its own database is not searched.")
    return complete


def import_manual(con, cache_dir, study: str, p: Protocol, q: Query, items: list[dict], files: list, total: int) -> int:
    """Saves what the person exported; for IEEE and ACM, together with what the open databases have (which comes first)."""
    opened = open_part(cache_dir, p, q) if q.source in ("ieee", "acm") else None
    return manual.save(con, study, p, q, items, files, total, opened)


def run_queries(con, cache_dir, study: str, p: Protocol, say=print, failures: list | None = None) -> dict:
    """`failures` (if given) receives one record per query that did not finish: source, query, type, total and message."""
    failures = [] if failures is None else failures
    done = failed = 0
    for q in p.queries:
        top = ranked.top_of(q.source, p)
        if con.execute("SELECT 1 FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 AND pilot=? AND top=?",
                       (study, q.source, q.query, p.pilot, top)).fetchone():
            done += 1
            continue
        how = manual.via(q.source, p.publisher_auto) if q.source in ("ieee", "acm") else None
        if manual.by_hand(q.source, p.publisher_auto):
            failed += 1
            say(f"  {q.source}: searched by you on {manual.NAMES[q.source]}, not imported yet (/auto guides you; or study import "
                f"{q.source} FILES --total N): {manual.search_url(q.source, q.query, p.year_from, p.year_to)}")
            failures.append({"source": q.source, "query": q.query, "kind": "manual", "message": "waiting for the export"})
            continue
        try:
            with record.collect_responses() as got:
                note, opened = None, None
                if top:
                    items, total, note = retrieve_ranked(q, cache_dir, top)
                else:
                    if how and how != "other_db":
                        opened = open_part(cache_dir, p, q)
                    items, total = retrieve(q, cache_dir, p.max_per_query, pilot=p.pilot, how=how)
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
        complete = bool(note) or len(items) >= (min(total, p.pilot) if p.pilot else total)
        saved = json.dumps(note) if note else manual.method_note(q.source, how)
        if opened:
            found, info = opened
            if info.get("failed"):
                say(f"  {q.source}: the open databases did not answer ({info['failed'][:150]}); going on with its own search")
            else:
                say(f"  {q.source}: {len(found)} from the open databases first")
            items, total = found + items, total + info["total"]
            saved = json.dumps(json.loads(saved) | {"open": info})
        ids: list[int] = []
        new, _ = add_candidates(con, items, ids)
        run = con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot,responses,top,note) "
                          "VALUES(?,?,?,?,?,?,?,?,?,?)", (study, q.source, q.query, total, len(items), int(complete), p.pilot,
                                                          record.dumped(got), top,
                                                          saved)).lastrowid
        con.executemany("INSERT OR IGNORE INTO hits(run_id,candidate_id) VALUES(?,?)", [(run, i) for i in ids])
        con.commit()
        done += complete
        failed += not complete
        if note:
            say(f"  {q.source}: {len(items)} satisfy the query among {note['examined']} works examined in {note['searches']} "
                f"word search(es), {new} new")
        else:
            say(f"  {q.source}: {len(items)}/{total} results, {new} new{'' if complete else ' (INCOMPLETE: run again)'}")
        if not complete:
            failures.append({"source": q.source, "query": q.query, "kind": "incomplete", "total": total,
                             "message": f"{len(items)} of {total}"})
    return {"complete_queries": done, "with_problem": failed}


def runs(con, study: str, p: Protocol) -> list:
    """Last complete run of each query of the current protocol."""
    out = []
    for q in p.queries:
        r = con.execute("SELECT * FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 AND pilot=? AND top=? "
                        "ORDER BY id DESC LIMIT 1", (study, q.source, q.query, p.pilot, ranked.top_of(q.source, p))).fetchone()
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
