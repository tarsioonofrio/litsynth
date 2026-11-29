"""Scopus Search API (descoberta primária). Chave em ELSEVIER_API_KEY; acesso institucional via proxy."""
import os
import urllib.parse

import httpx

from ... import obs, record
from .common import cache_get, cache_put, http, throttle

URL = "https://api.elsevier.com/content/search/scopus"
ABSTRACT_URL = "https://api.elsevier.com/content/abstract/eid/"


def _proxy() -> str | None:
    host, u, p = os.environ.get("PROXY_HOST"), os.environ.get("PROXY_USER"), os.environ.get("PROXY_PASS")
    if host and u and p:
        return f"http://{urllib.parse.quote(u, safe='')}:{urllib.parse.quote(p, safe='')}@{host}"
    return None


def request(params: dict, url: str = URL) -> httpx.Response:
    """Uma chamada à API do Scopus (por padrão, a Search API), repetindo em 429."""
    key = os.environ.get("ELSEVIER_API_KEY", "")
    if not key and not record.replay_now():
        raise RuntimeError("ELSEVIER_API_KEY não configurada (.env do projeto)")
    for attempt in range(4):
        throttle("scopus", 0.5)  # ≤ 2 req/s
        with httpx.Client(proxy=_proxy(), timeout=60) as c:
            r = http("scopus", "GET", url, client=c, params=params, headers={"X-ELS-APIKey": key, "Accept": "application/json"})
        if r.status_code != 429 or record.replay_now():
            break
        throttle("scopus-backoff", 2.0 ** (attempt + 1))
    return r


def references(eid: str, start: int = 1) -> httpx.Response:
    """Uma página (até 40) da lista de referências de um artigo (Abstract Retrieval API; exige direito à visão REF)."""
    return request({"view": "REF"} | ({"startref": start} if start > 1 else {}), f"{ABSTRACT_URL}{urllib.parse.quote(eid)}")


def item(e: dict) -> dict:
    authors = "; ".join(dict.fromkeys(a.get("authname", "") for a in (e.get("author") or []) if a.get("authname")))
    return {"title": e.get("dc:title", ""), "doi": e.get("prism:doi"), "eid": e.get("eid"),
            "year": int(e["prism:coverDate"][:4]) if e.get("prism:coverDate") else None,
            "venue": e.get("prism:publicationName", ""), "authors": authors or e.get("dc:creator", ""),
            "abstract": e.get("dc:description") or "", "source": "scopus", "cited_by": e.get("citedby-count")}


def search(query: str, cache_dir, max_results: int = 200, ttl_days: float = 7, page: int = 25) -> tuple[list[dict], dict]:
    out: list[dict] = []
    start, total, cache_path, hits, view = 0, None, "", 0, "COMPLETE"
    while len(out) < max_results and (total is None or start < total):
        params = {"query": query, "view": view, "count": min(page, max_results - len(out)), "start": start, "sort": "-coverDate"}
        data = cache_get(cache_dir, "scopus", params, ttl_days)
        if data is None:
            r = request(params)
            if view == "COMPLETE" and r.status_code in (401, 403):  # sem direito à visão com resumo
                obs.event("scopus_no_complete_view", status=r.status_code)
                view = "STANDARD"
                continue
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
        out += [item(e) for e in entries]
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
