"""Scopus Search API (descoberta primária). Chave em ELSEVIER_API_KEY; acesso institucional via proxy."""
import os
import urllib.parse

import httpx

from .common import cache_get, cache_put, http, throttle

URL = "https://api.elsevier.com/content/search/scopus"


def _proxy() -> str | None:
    host, u, p = os.environ.get("PROXY_HOST"), os.environ.get("PROXY_USER"), os.environ.get("PROXY_PASS")
    if host and u and p:
        return f"http://{urllib.parse.quote(u, safe='')}:{urllib.parse.quote(p, safe='')}@{host}"
    return None


def search(query: str, cache_dir, max_results: int = 200, ttl_days: float = 7, page: int = 25) -> tuple[list[dict], dict]:
    key = os.environ.get("ELSEVIER_API_KEY", "")
    out: list[dict] = []
    start, total, cache_path, hits = 0, None, "", 0
    while len(out) < max_results and (total is None or start < total):
        params = {"query": query, "view": "STANDARD", "count": min(page, max_results - len(out)),
                  "start": start, "sort": "-coverDate"}
        data = cache_get(cache_dir, "scopus", params, ttl_days)
        if data is None:
            if not key:
                raise RuntimeError("ELSEVIER_API_KEY não configurada (.env do projeto)")
            throttle("scopus", 0.5)  # ≤ 2 req/s
            for attempt in range(4):
                with httpx.Client(proxy=_proxy(), timeout=60) as c:
                    r = http("scopus", "GET", URL, client=c, params=params, headers={"X-ELS-APIKey": key, "Accept": "application/json"})
                if r.status_code != 429:
                    break
                throttle("scopus-backoff", 2.0 ** (attempt + 1))
            r.raise_for_status()
            data = r.json()
            cache_path = cache_put(cache_dir, "scopus", params, data)
        else:
            hits += 1
        res = data.get("search-results", {})
        total = int(res.get("opensearch:totalResults", 0))
        entries = [e for e in res.get("entry", []) if "error" not in e]
        if not entries:
            break
        for e in entries:
            out.append({"title": e.get("dc:title", ""), "doi": e.get("prism:doi"), "eid": e.get("eid"),
                        "year": int(e["prism:coverDate"][:4]) if e.get("prism:coverDate") else None,
                        "venue": e.get("prism:publicationName", ""), "authors": e.get("dc:creator", ""),
                        "abstract": "", "source": "scopus", "cited_by": e.get("citedby-count")})
        start += len(entries)
    return out, {"n": len(out), "total": total, "cache_hits": hits, "cache_path": cache_path}


def lookup(c, cache_dir) -> dict:
    """Verifica um candidato no Scopus por DOI (ou título exato); devolve o primeiro registro."""
    q = f'DOI("{c["doi"]}")' if c["doi"] else 'TITLE("' + (c["title"] or "").replace('"', " ")[:200] + '")'
    items, _ = search(q, cache_dir, max_results=3, page=3)
    if not items:
        return {"found": False}
    i = items[0]
    return {"found": True, "title": i["title"], "year": i["year"], "venue": i["venue"], "doi": i.get("doi"),
            "citations": int(i["cited_by"]) if str(i.get("cited_by") or "").isdigit() else None, "authors": i["authors"]}
