"""Snowballing (Wohlin): start set, references (backward) and citations (forward) of the included ones, until saturation.

Primary source: Scopus (if there is a key). Semantic Scholar and OpenAlex come in only when the article is not in Scopus, the list
does not come, the subscription gives no access, or a failure is explicitly accepted. A transient failure is retried, not replaced.
Each query is kept in `snow_runs` (source, how many found, complete or not and why), for the report.
"""
import json
import time
import urllib.parse
from difflib import SequenceMatcher

import httpx

from .. import obs, record
from ..tools import clock
from ..tools.search import openalex, scopus, semanticscholar
from ..tools.search.common import add_candidates, norm_doi, norm_title
from .protocol import Protocol, arxiv_ref, available
from .screen import decisions, eligible, included
from .search import _openalex_get, records

DIRECTIONS = ("backward", "forward")
FIELDS = "title,abstract,year,venue,authors,externalIds"
ERRORS = (httpx.HTTPError, RuntimeError, KeyError, ValueError)
# stored in snow_runs.note and compared by flow and replay: the values do not change with the interface language
UNAVAILABLE = "artigo ou lista indisponível"
NO_ACCESS = "sem acesso (chave ou assinatura)"
ACCEPTED = "falha aceita pelo usuário"
RETRY_WAITS = (5, 30)  # Scopus: new attempts before recording the failure


class TooMany(RuntimeError):
    pass


class NoAccess(RuntimeError):
    pass


def _same(a: str, b: str) -> bool:
    return SequenceMatcher(None, norm_title(a), norm_title(b)).ratio() >= 0.95


# ---------------------------------------------------------------- Scopus

def _checked(r) -> dict:
    if r.status_code in (401, 403):
        raise NoAccess(f"Scopus: HTTP {r.status_code}; check the key, the subscription and the institution proxy")
    r.raise_for_status()
    return r.json()


def _scopus_search(query: str, view: str = "STANDARD", cursor: str | None = None) -> tuple[list[dict], int, str | None]:
    params = {"query": query, "view": view, "count": 25} | ({"cursor": cursor} if cursor else {})
    res = _checked(scopus.request(params))["search-results"]
    entries = [e for e in res.get("entry", []) if "error" not in e]
    return entries, int(res.get("opensearch:totalResults", 0)), (res.get("cursor") or {}).get("@next") if entries else None


def _scopus_find(c: dict, view: str = "STANDARD") -> dict | None:
    """Record of the article in Scopus, by EID, DOI or title."""
    if c.get("eid") and view == "STANDARD":
        return {"eid": c["eid"]}
    for field, value in (("EID", c.get("eid")), ("DOI", c.get("doi"))):
        if value and '"' not in value:
            if entries := _scopus_search(f'{field}("{value}")', view)[0]:
                return entries[0]
    words = " ".join(norm_title(c.get("title") or "").split()[:20])
    if not words:
        return None
    return next((e for e in _scopus_search(f'TITLE("{words}")', view)[0] if _same(c["title"], e.get("dc:title") or "")), None)


def _scopus_reference(x: dict) -> dict:
    """Item from the list itself; in unresolved references the title comes in the venue field."""
    authors = ((x.get("author-list") or {}).get("author")) or []
    date = x.get("prism:coverDate") or ""
    return {"title": x.get("title") or x.get("sourcetitle") or "", "abstract": "", "year": int(date[:4]) if date[:4].isdigit() else None,
            "venue": x.get("sourcetitle", "") if x.get("title") else "", "doi": x.get("ce:doi"), "arxiv_id": None,
            "eid": x.get("scopus-eid"), "authors": "; ".join(a.get("ce:indexed-name", "") for a in authors[:12]), "source": "scopus"}


def _scopus_backward(eid: str, limit: int) -> list[dict] | None:
    refs, total = [], None
    while total is None or len(refs) < total:
        r = scopus.references(eid, len(refs) + 1)
        if r.status_code == 404:
            return None
        got = (_checked(r).get("abstracts-retrieval-response") or {}).get("references") or {}
        page = got.get("reference") or []
        page = [page] if isinstance(page, dict) else page
        total = int(got.get("@total-references") or 0)
        if total > limit:
            raise TooMany(f"{total} references")
        if not total:
            return None
        if not page:
            raise RuntimeError(f"Scopus: incomplete reference list ({len(refs)} of {total})")
        refs += page
    # metadata and abstract come from the search by EID; only resolved references have their own record
    eids = [x["scopus-eid"] for x in refs if x.get("title") and x.get("scopus-eid")]
    full = {}
    for i in range(0, len(eids), 25):
        entries = _scopus_search(" OR ".join(f"EID({e})" for e in eids[i:i + 25]), "COMPLETE")[0]
        full |= {e.get("eid"): scopus.item(e) for e in entries}
    return [full.get(x.get("scopus-eid")) or _scopus_reference(x) for x in refs]


def _scopus_forward(eid: str, limit: int) -> list[dict]:
    out, cursor, total = [], "*", 0
    while cursor:
        entries, total, cursor = _scopus_search(f"REF({eid})", "COMPLETE", cursor)
        if total > limit:
            raise TooMany(f"{total} citations")
        out += [scopus.item(e) for e in entries]
        if len(out) >= total:
            break
    if len(out) < total:
        raise RuntimeError(f"Scopus: incomplete citation list ({len(out)} of {total})")
    return out


def scopus_neighbours(c: dict, direction: str, limit: int) -> list[dict] | None:
    """None if the article is not in Scopus or there is no reference list."""
    found = _scopus_find(c)
    if not found or not found.get("eid"):
        return None
    return (_scopus_backward if direction == "backward" else _scopus_forward)(found["eid"], limit)


def complete_records(items: list[dict], say=print) -> None:
    """References that came with the title only: year, DOI and abstract from OpenAlex, when there are any. The list does not change."""
    for it in items:
        if it.get("abstract") or it.get("doi") or not it.get("title"):
            continue
        try:
            work = _oa_find({"title": it["title"]})
        except ERRORS as e:
            obs.error("study.snowball.complete", e, title=it["title"])
            say("  OpenAlex unavailable: some references stay without abstract")
            return
        if work:
            for key, value in openalex.item(work).items():
                if key in ("abstract", "doi", "year", "venue", "authors", "arxiv_id") and value and not it.get(key):
                    it[key] = value


# ---------------------------------------------------------------- Semantic Scholar

def _s2_item(p: dict) -> dict:
    ids = p.get("externalIds") or {}
    return {"title": p.get("title") or "", "abstract": p.get("abstract") or "", "year": p.get("year"), "venue": p.get("venue") or "",
            "authors": "; ".join(a.get("name", "") for a in (p.get("authors") or [])[:12]), "doi": ids.get("DOI"),
            "arxiv_id": ids.get("ArXiv"), "source": "semanticscholar"}


def _s2_json(path: str, params: dict) -> dict | None:
    r = semanticscholar._request("GET", path, params=params)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


_found: dict[str, dict] = {}  # avoids repeating the search for the same article (tight rate limit)


def _s2_find(c: dict) -> dict | None:
    key = c.get("doi") or c.get("arxiv_id") or c["title"]
    if key not in _found:
        got = _s2_lookup(c)
        if not got:
            return None
        _found[key] = got
    return _found[key]


def _s2_lookup(c: dict) -> dict | None:
    for ref in ([f"DOI:{urllib.parse.quote(c['doi'], safe='/')}"] if c.get("doi") else []) + (
            [f"ARXIV:{c['arxiv_id']}"] if c.get("arxiv_id") else []):
        d = _s2_json(f"/paper/{ref}", {"fields": FIELDS})
        if d:
            return d
    if not c["title"]:
        return None
    d = _s2_json("/paper/search/match", {"query": c["title"][:200], "fields": FIELDS})
    return next((x for x in (d or {}).get("data", []) if _same(c["title"], x.get("title") or "")), None)


def s2_neighbours(c: dict, direction: str, limit: int) -> list[dict] | None:
    """None if the article does not exist in the database or it does not release the list (common for references of some publishers)."""
    found = _s2_find(c)
    if not found:
        return None
    path, key = ("references", "citedPaper") if direction == "backward" else ("citations", "citingPaper")
    out, offset = [], 0
    while offset is not None:
        d = _s2_json(f"/paper/{found['paperId']}/{path}", {"fields": FIELDS, "limit": 1000, "offset": offset})
        if d is None or d.get("data") is None:
            return None
        out += [_s2_item(x[key]) for x in d["data"] if (x.get(key) or {}).get("title")]
        offset = d.get("next")
        if len(out) > limit or (offset or 0) >= 9000:  # the API does not paginate beyond this: do not cut silently
            raise TooMany(f"more than {min(limit, 9000)} articles")
    return out


# ---------------------------------------------------------------- OpenAlex

def _oa_find(c: dict) -> dict | None:
    dois = [c["doi"]] if c.get("doi") else []
    if c.get("arxiv_id"):
        dois.append(f"10.48550/arxiv.{c['arxiv_id'].split('v')[0]}")
    for doi in dois:
        res = _openalex_get({"filter": f"doi:{doi}", "per-page": 1}).get("results", [])
        if res:
            return res[0]
    words = " ".join(norm_title(c["title"]).split()[:20])
    if not words:
        return None
    res = _openalex_get({"filter": f"title.search:{words}", "per-page": 5}).get("results", [])
    return next((w for w in res if _same(c["title"], w.get("title") or "")), None)


def oa_neighbours(c: dict, direction: str, limit: int) -> list[dict] | None:
    work = _oa_find(c)
    if not work:
        return None
    if direction == "backward":
        ids = [w.rsplit("/", 1)[-1] for w in work.get("referenced_works") or []]
        if not ids:
            return None
        if len(ids) > limit:
            raise TooMany(f"{len(ids)} references")
        out = []
        for i in range(0, len(ids), 50):
            d = _openalex_get({"filter": "openalex:" + "|".join(ids[i:i + 50]), "per-page": 50})
            out += [openalex.item(w) for w in d.get("results", [])]
        return out
    out, cursor, wid = [], "*", work["id"].rsplit("/", 1)[-1]
    while cursor:
        d = _openalex_get({"filter": f"cites:{wid}", "per-page": 200, "cursor": cursor})
        if d["meta"]["count"] > limit:
            raise TooMany(f"{d['meta']['count']} citations")
        out += [openalex.item(w) for w in d.get("results", [])]
        cursor = d["meta"].get("next_cursor") if d.get("results") else None
    return out


PRIMARY = {"scopus": scopus_neighbours}
SOURCES = {"semanticscholar": s2_neighbours, "openalex": oa_neighbours}  # alternatives (both are queried)


NEIGHBOURS = {"scopus": scopus_neighbours, "semanticscholar": s2_neighbours, "openalex": oa_neighbours}  # for the retry


def primary() -> dict:
    return {name: fn for name, fn in PRIMARY.items() if name in available()}


def _retrying(fn, *args):
    for wait in (*RETRY_WAITS, None):
        try:
            return fn(*args)
        except (TooMany, NoAccess):
            raise
        except ERRORS as e:
            if wait is None:
                raise
            obs.event("study_snowball_retry", wait=wait, error=f"{type(e).__name__}: {e}"[:300])
            time.sleep(wait)


# ---------------------------------------------------------------- start set

def resolve(con, ref: str) -> int | None:
    """Candidate for a DOI or title of the start set: the one in the database, or the one recorded in a source."""
    aid = arxiv_ref(ref)
    doi, nt = norm_doi(ref), norm_title(ref)
    for r in con.execute("SELECT id, doi, arxiv_id, title FROM candidates"):
        if (aid and (r["arxiv_id"] or "").split("v")[0] == aid) or (r["doi"] and norm_doi(r["doi"]) == doi) \
                or norm_title(r["title"]) == nt:
            return r["id"]
    c = {"doi": doi if doi and doi.startswith("10.") and not aid else None, "arxiv_id": aid, "title": "" if aid else ref}
    scopus_first = [("scopus", lambda c: _scopus_find(c, "COMPLETE"), scopus.item)] if primary() else []
    for name, find, item in (*scopus_first, ("semanticscholar", _s2_find, _s2_item), ("openalex", _oa_find, openalex.item)):
        try:
            found = find(c)
        except ERRORS as e:
            obs.error("study.snowball.resolve", e, source=name, ref=ref)
            continue
        if found:
            ids: list[int] = []
            add_candidates(con, [item(found)], ids)
            return ids[0] if ids else None
    return None


LOOKUP = ("id", "doi", "arxiv_id", "eid", "title")  # what the sources use to find the article


def lookup_input(c: dict) -> str:
    return json.dumps({k: c.get(k) for k in LOOKUP}, ensure_ascii=False)


def _record(con, study: str, iteration: int, parent, direction: str, source: str, items, complete: bool, note: str = "",
            responses: list | None = None, asked: str | None = None) -> int:
    ids: list[int] = []
    new, _ = add_candidates(con, items, ids) if items else (0, 0)
    run = con.execute("INSERT INTO snow_runs(study,iteration,parent_id,direction,source,found,complete,note,responses,input) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?)", (study, iteration, parent, direction, source, len(items), int(complete), note,
                                                      record.dumped(responses or []), asked)).lastrowid
    con.executemany("INSERT OR IGNORE INTO snow_links(run_id,candidate_id) VALUES(?,?)", [(run, i) for i in ids if i != parent])
    con.commit()
    return new


def start_set(con, study: str, p: Protocol, say=print) -> int:
    """Records the protocol's known_papers as round 0 (they also go through screening). Returns how many are missing."""
    done = {r[0] for r in con.execute("SELECT note FROM snow_runs WHERE study=? AND direction='start' AND complete=1", (study,))}
    missing = 0
    for ref in p.known_papers:
        if ref in done:
            continue
        cid = resolve(con, ref)
        if cid is None:
            missing += 1
            say(f"  start set: NOT FOUND {ref}")
            continue
        run = con.execute("INSERT INTO snow_runs(study,iteration,parent_id,direction,source,found,complete,note) "
                          "VALUES(?,0,NULL,'start','protocol',1,1,?)", (study, ref)).lastrowid
        con.execute("INSERT OR IGNORE INTO snow_links(run_id,candidate_id) VALUES(?,?)", (run, cid))
        con.commit()
        say(f"  conjunto inicial: #{cid} {ref[:80]}")
    return missing


# ---------------------------------------------------------------- iteration

def expanded(con, study: str) -> set[tuple[int, str]]:
    """(article, direction) answered by Scopus or by all the alternatives (a network failure stays pending and is retried)."""
    marks = ",".join("?" * len(SOURCES))
    return {(r[0], r[1]) for r in con.execute(
        "SELECT parent_id, direction FROM snow_runs WHERE study=? AND complete=1 AND parent_id IS NOT NULL "
        "GROUP BY parent_id, direction HAVING max(source='scopus' AND note='')=1 "
        f"OR count(DISTINCT CASE WHEN source IN ({marks}) THEN source END)>=?", (study, *SOURCES, len(SOURCES)))}


def frontier(con, study: str, p: Protocol, from_title: bool = False) -> list[dict]:
    """Included ones not expanded yet. Requires the screening up to date."""
    from .mapping import abstract_only
    from_title = from_title or abstract_only(con, study, p)  # no full texts in a mapping by abstract
    phase = "title" if from_title else "fulltext"
    crit = p.criteria_hash()
    title = decisions(con, study, "title", crit)
    pending = [r["id"] for r in eligible(con, study, "title", p) if "final" not in title.get(r["id"], {})]
    if pending:
        raise SystemExit(f"litsynth: {len(pending)} articles without title screening; run study screen title.")
    if phase == "fulltext":
        full = decisions(con, study, "fulltext", crit)
        pending = [r["id"] for r in eligible(con, study, "fulltext", p) if "final" not in full.get(r["id"], {})]
        if pending:
            raise SystemExit(f"litsynth: {len(pending)} articles without full-text screening; run study screen fulltext "
                             "(or use study snowball --from title).")
    d = decisions(con, study, phase, crit)
    from .select import deferred
    skip = deferred(con, study, p)  # a non-prioritized one is not expanded
    rows = [r for r in eligible(con, study, phase, p)
            if d.get(r["id"], {}).get("final", {}).get("decision") == "include" and r["id"] not in skip]
    done = expanded(con, study)
    return [dict(r) for r in rows if any((r["id"], x) not in done for x in DIRECTIONS)]


def next_iteration(con, study: str) -> int:
    """The round the next `iterate` does: the interrupted one or a new one."""
    open_ = con.execute("SELECT value FROM meta WHERE key=?", (f"snow_open:{study}",)).fetchone()
    return json.loads(open_[0])["iteration"] if open_ else _last(con, study) + 1


def iterate(con, study: str, p: Protocol, from_title: bool = False, say=print, accept_failures: bool = False) -> dict:
    """One iteration. Interrupted or with a source failure, the next command finishes the same one before opening another."""
    if "snowballing" not in p.methods:
        raise SystemExit("litsynth: the protocol does not include snowballing.")
    missing = start_set(con, study, p, say)
    if missing:
        raise SystemExit(f"litsynth: {missing} articles of the start set were not found; fix known_papers.")
    if not records(con, study, p):
        raise SystemExit("litsynth: no start set (known_papers) and no search results.")
    key = f"snow_open:{study}"
    open_ = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if open_:
        state = json.loads(open_[0])
        wanted = set(state["ids"])
        todo = [r for r in records(con, study, p) if r["id"] in wanted]
        say(f"  resuming iteration {state['iteration']}")
    else:
        todo = frontier(con, study, p, from_title)
        if not todo:
            return {"status": "saturated: no included article left to expand", "iterations": _last(con, study),
                    "phase": "title" if from_title else "fulltext"}
        state = {"iteration": _last(con, study) + 1, "ids": [r["id"] for r in todo], "from_title": from_title}
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, json.dumps(state)))
        con.commit()
    iteration = state["iteration"]
    before = {r["id"] for r in records(con, study, p) if r["batch"] < iteration}
    unavailable, failed, warned = [], [], False
    scopus_failed = 0  # transient Scopus failures (retried without success): the caller decides whether to use the alternatives
    for n, c in enumerate(todo, 1):
        for direction in DIRECTIONS:
            answered = dict(con.execute("SELECT source, note FROM snow_runs WHERE study=? AND parent_id=? AND direction=? "
                                        "AND complete=1", (study, c["id"], direction)).fetchall())

            def ask(name, fn):
                """True if the source gave the list. Records the result; a failure leaves the query pending."""
                asked = lookup_input(c)
                with record.collect_responses() as got:
                    return consult(name, fn, asked, got)

            def consult(name, fn, asked, got):
                try:
                    items = _retrying(fn, c, direction, p.max_per_paper) if name == "scopus" else fn(c, direction, p.max_per_paper)
                except NoAccess as e:
                    nonlocal warned
                    obs.error("study.snowball", e, source=name, direction=direction, candidate_id=c["id"])
                    _record(con, study, iteration, c["id"], direction, name, [], True, NO_ACCESS)
                    if not warned:
                        say(f"  {e}; going on with Semantic Scholar and OpenAlex (recorded)")
                        warned = True
                    return False
                except TooMany as e:
                    _record(con, study, iteration, c["id"], direction, name, [], False, str(e))
                    failed.append((c["id"], direction, name))
                    say(f"  #{c['id']} {direction} {name}: {e}; increase max_per_paper (study approve --reason) to expand")
                    return None
                except ERRORS as e:
                    nonlocal scopus_failed
                    obs.error("study.snowball", e, source=name, direction=direction, candidate_id=c["id"])
                    _record(con, study, iteration, c["id"], direction, name, [], False, f"{type(e).__name__}: {str(e)[:200]}")
                    failed.append((c["id"], direction, name))
                    scopus_failed += name == "scopus"
                    say(f"  #{c['id']} {direction} {name}: ERROR {type(e).__name__}: {str(e)[:120]}")
                    return None
                if name == "scopus" and items:
                    complete_records(items, say)
                _record(con, study, iteration, c["id"], direction, name, items or [], True,
                        "" if items is not None else UNAVAILABLE, got, asked)
                return items is not None

            if answered.get("scopus") != "":
                skip = False
                for name, fn in primary().items():
                    if name not in answered:
                        got = ask(name, fn)
                        # with a list, does not query the alternatives; with a failure, only after it is accepted
                        skip = got is True or (got is None and not accept_failures)
                if not skip:
                    for name, fn in SOURCES.items():
                        if name not in answered:
                            ask(name, fn)
            got = con.execute("SELECT 1 FROM snow_runs WHERE study=? AND parent_id=? AND direction=? AND complete=1 AND note=''",
                              (study, c["id"], direction)).fetchone()
            if not got:
                unavailable.append((c["id"], direction))
        say(f"  iteration {iteration}: {n}/{len(todo)} articles expanded{clock.note(n, len(todo))}")
    new = len({r["id"] for r in records(con, study, p)} - before)
    out = {"iteration": iteration, "expanded": len(todo), "new_articles": new, "no_list_in_any_source": unavailable}
    if failed and not accept_failures:
        return out | {"failures": failed, "scopus_failed": scopus_failed, "next": "run study snowball again to complete this iteration "
                                                   "(--force accepts the failure and records it as a gap)"}
    for cid, direction, name in failed:  # gap accepted by the user: stops blocking and stays in the record
        _record(con, study, iteration, cid, direction, name, [], True, ACCEPTED)
    con.execute("DELETE FROM meta WHERE key=?", (key,))
    con.commit()
    return out | {"next": "study screen title" if new else "no new article: the citation search saturated"}


def served(con, study: str) -> list[dict]:
    """Per expansion (article and direction): which sources gave the list, how many records and why Scopus did not serve."""
    out: dict[tuple, dict] = {}
    for r in con.execute("SELECT * FROM snow_runs WHERE study=? AND parent_id IS NOT NULL AND complete=1 ORDER BY iteration, "
                         "parent_id, direction, id", (study,)):
        row = out.setdefault((r["parent_id"], r["direction"]), {"iteration": r["iteration"], "parent": r["parent_id"],
                                                               "direction": r["direction"], "sources": {}, "scopus": None})
        if not r["note"]:
            row["sources"][r["source"]] = r["found"]
        elif r["source"] == "scopus":
            row["scopus"] = r["note"]
    return list(out.values())


def _last(con, study: str) -> int:
    return con.execute("SELECT coalesce(max(iteration), 0) FROM snow_runs WHERE study=?", (study,)).fetchone()[0]


def table(con, study: str, p: Protocol) -> list[dict]:
    """Per iteration: expanded, returned, new unique ones, included and unavailable lists."""
    rows = records(con, study, p)
    inc = {r["id"] for r in included(con, study, p)[0]}
    out = []
    for i in range(0, _last(con, study) + 1):
        runs = con.execute("SELECT * FROM snow_runs WHERE study=? AND iteration=?", (study, i)).fetchall()
        new = [r for r in rows if r["batch"] == i]
        pairs = {(r["parent_id"], r["direction"]) for r in runs if r["parent_id"]}
        answered = {(r["parent_id"], r["direction"]) for r in runs if r["complete"] and not r["note"]}
        out.append({"iteration": i, "expanded": len({c for c, _ in pairs}),
                    "backward": sum(r["found"] for r in runs if r["direction"] == "backward"),
                    "forward": sum(r["found"] for r in runs if r["direction"] == "forward"),
                    "new": len(new), "included": sum(r["id"] in inc for r in new), "unanswered": len(pairs - answered)})
    return out
