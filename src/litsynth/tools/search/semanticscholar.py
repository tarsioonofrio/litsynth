"""Semantic Scholar Graph API: boolean database search (bulk endpoint) and lookup of an article by DOI, arXiv ID or title."""
import os
import time
import urllib.parse

import httpx

from ... import obs, record
from .common import cache_get, cache_put, http, throttle

BASE = "https://api.semanticscholar.org/graph/v1"
FIELDS = "title,year,venue,authors,externalIds,citationCount"
BATCH = 500
BACKOFF = (2, 5, 10, 20, 30)  # wait (s) after each 429; title search is the most limited


def _request(method: str, path: str, **kw) -> httpx.Response:
    """API call respecting the interval and retrying on 429; returns the last response."""
    headers = {"x-api-key": os.environ["SEMANTIC_SCHOLAR_API_KEY"]} if os.environ.get("SEMANTIC_SCHOLAR_API_KEY") else {}
    for wait in (*BACKOFF, None):
        throttle("s2", 1.1)
        r = http("semanticscholar", method, BASE + path, headers=headers, timeout=60, **kw)
        if r.status_code != 429 or wait is None or record.replay_now():
            break
        time.sleep(wait)
    return r


SEARCH_FIELDS = "title,year,venue,authors,externalIds,abstract"


def item(p: dict) -> dict:
    ids = p.get("externalIds") or {}
    return {"title": " ".join((p.get("title") or "").split()), "doi": ids.get("DOI"), "year": p.get("year"), "venue": p.get("venue") or "",
            "abstract": p.get("abstract") or "", "arxiv_id": ids.get("ArXiv"), "source": "semanticscholar",
            "authors": "; ".join(a.get("name", "") for a in (p.get("authors") or [])[:30])}


def search_page(query: str, token: str | None = None) -> tuple[list[dict], int, str | None]:
    """One page (up to 1000) of the bulk search: (records, approximate total, continuation token)."""
    params = {"query": query, "fields": SEARCH_FIELDS} | ({"token": token} if token else {})
    r = _request("GET", "/paper/search/bulk", params=params)
    if r.status_code in (401, 403):
        raise RuntimeError(f"Semantic Scholar: no access ({r.status_code}); check SEMANTIC_SCHOLAR_API_KEY")
    if r.status_code == 429:
        raise RuntimeError("Semantic Scholar: persistent rate limit (429); " + (
            "try again later" if os.environ.get("SEMANTIC_SCHOLAR_API_KEY") else "configure SEMANTIC_SCHOLAR_API_KEY or try later"))
    r.raise_for_status()
    try:
        data = r.json()
        total, found = int(data["total"]), [item(p) for p in data.get("data") or [] if p.get("title")]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        art = obs.capture("semanticscholar-search-response", {"response.txt": r.text[:200_000]})
        obs.error("semanticscholar.parse", e, query=query, status=r.status_code, artifact=art)
        raise RuntimeError(f"Semantic Scholar returned an unrecognized search response [artifacts: {art}]") from e
    return found, total, data.get("token")


def _get(path: str, params: dict, cache_dir, ttl_days: float = 30) -> dict | None:
    key = {"path": path, **params}
    hit = cache_get(cache_dir, "s2", key, ttl_days)
    if hit is not None:
        return hit or None
    r = _request("GET", path, params=params)
    if r.status_code == 429:
        raise RuntimeError("Semantic Scholar: persistent rate limit (429); "
                           + ("key in use, try /verify again later" if os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
                              else "configure SEMANTIC_SCHOLAR_API_KEY"))
    if r.status_code == 404:
        cache_put(cache_dir, "s2", key, {})
        return None
    r.raise_for_status()
    data = r.json()
    cache_put(cache_dir, "s2", key, data)
    return data


def _paths(c) -> list[tuple[str, str]]:
    """(id in the API format, path used as cache key) for the article's identifiers."""
    out = []
    if c["doi"]:
        out.append((f"DOI:{c['doi']}", f"/paper/DOI:{urllib.parse.quote(c['doi'], safe='/')}"))
    if c["arxiv_id"]:
        out.append((f"ARXIV:{c['arxiv_id']}", f"/paper/ARXIV:{c['arxiv_id']}"))
    return out


def prefetch(cands, cache_dir, ttl_days: float = 30) -> int:
    """Batch lookup (up to 500 IDs per request), saved to the same cache as `lookup`. Returns how many IDs it resolved.

    Whatever has no DOI/arXiv or is not found by ID is still searched one by one (by title) in `lookup`.
    """
    todo = {}
    for c in cands:
        for pid, path in _paths(c):
            if cache_get(cache_dir, "s2", {"path": path, "fields": FIELDS}, ttl_days) is None:
                todo[pid] = path
    ids, found = list(todo), 0
    for i in range(0, len(ids), BATCH):
        part = ids[i:i + BATCH]
        r = _request("POST", "/paper/batch", params={"fields": FIELDS}, json={"ids": part})
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list) or len(data) != len(part):
            raise RuntimeError(f"Semantic Scholar: unexpected batch response ({len(part)} IDs requested)")
        for pid, paper in zip(part, data):
            cache_put(cache_dir, "s2", {"path": todo[pid], "fields": FIELDS}, paper or {})
            found += bool(paper)
    return found


def cached(c, cache_dir, ttl_days: float = 30) -> bool:
    """True if `lookup` answers from the cache alone (no network)."""
    return any(cache_get(cache_dir, "s2", {"path": path, "fields": FIELDS}, ttl_days) for _, path in _paths(c))


def citations(cands, cache_dir) -> dict[int, int]:
    """{id: citations} of the articles with DOI or arXiv ID found in the database (batch lookup)."""
    prefetch(cands, cache_dir, ttl_days=7)
    out = {}
    for c in cands:
        for _, path in _paths(c):
            n = (cache_get(cache_dir, "s2", {"path": path, "fields": FIELDS}, 7) or {}).get("citationCount")
            if n is not None:
                out[c["id"]] = n
                break
    return out


def _norm(p: dict | None) -> dict:
    if not p:
        return {"found": False}
    return {"found": True, "title": p.get("title") or "", "year": p.get("year"), "venue": p.get("venue") or "",
            "doi": (p.get("externalIds") or {}).get("DOI"), "citations": p.get("citationCount"),
            "authors": "; ".join(a.get("name", "") for a in (p.get("authors") or [])[:12])}


def lookup(c, cache_dir) -> dict:
    """c: a row of candidates (doi, arxiv_id, title)."""
    for _, path in _paths(c):
        r = _get(path, {"fields": FIELDS}, cache_dir)
        if r:
            return _norm(r)
    res = _get("/paper/search", {"query": c["title"][:200], "fields": FIELDS, "limit": 3}, cache_dir)
    data = (res or {}).get("data") or []
    return _norm(data[0]) if data else {"found": False}
