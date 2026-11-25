"""Semantic Scholar Graph API: consulta de um artigo por DOI, arXiv ID ou título (verificação de referências)."""
import os
import urllib.parse

import httpx

from .common import cache_get, cache_put, http, throttle

BASE = "https://api.semanticscholar.org/graph/v1"
FIELDS = "title,year,venue,authors,externalIds,citationCount"


def _get(path: str, params: dict, cache_dir, ttl_days: float = 30) -> dict | None:
    key = {"path": path, **params}
    hit = cache_get(cache_dir, "s2", key, ttl_days)
    if hit is not None:
        return hit or None
    headers = {"x-api-key": os.environ["SEMANTIC_SCHOLAR_API_KEY"]} if os.environ.get("SEMANTIC_SCHOLAR_API_KEY") else {}
    for attempt in range(5):
        throttle("s2", 1.1)
        r = http("semanticscholar", "GET", BASE + path, params=params, headers=headers, timeout=60)
        if r.status_code == 429:  # sem chave o limite é compartilhado e baixo
            throttle("s2-backoff", 3.0 * (attempt + 1))
            continue
        if r.status_code == 404:
            cache_put(cache_dir, "s2", key, {})
            return None
        r.raise_for_status()
        data = r.json()
        cache_put(cache_dir, "s2", key, data)
        return data
    raise RuntimeError("Semantic Scholar: limite de requisições (429) persistente; "
                       + ("chave em uso, tente /verify de novo mais tarde" if headers else "configure SEMANTIC_SCHOLAR_API_KEY"))


def _norm(p: dict | None) -> dict:
    if not p:
        return {"found": False}
    return {"found": True, "title": p.get("title") or "", "year": p.get("year"), "venue": p.get("venue") or "",
            "doi": (p.get("externalIds") or {}).get("DOI"), "citations": p.get("citationCount"),
            "authors": "; ".join(a.get("name", "") for a in (p.get("authors") or [])[:12])}


def lookup(c, cache_dir) -> dict:
    """c: linha de candidates (doi, arxiv_id, title)."""
    if c["doi"]:
        r = _get(f"/paper/DOI:{urllib.parse.quote(c['doi'], safe='/')}", {"fields": FIELDS}, cache_dir)
        if r:
            return _norm(r)
    if c["arxiv_id"]:
        r = _get(f"/paper/ARXIV:{c['arxiv_id']}", {"fields": FIELDS}, cache_dir)
        if r:
            return _norm(r)
    res = _get("/paper/search", {"query": c["title"][:200], "fields": FIELDS, "limit": 3}, cache_dir)
    data = (res or {}).get("data") or []
    return _norm(data[0]) if data else {"found": False}
