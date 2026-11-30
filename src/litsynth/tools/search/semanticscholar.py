"""Semantic Scholar Graph API: consulta de um artigo por DOI, arXiv ID ou título (verificação de referências)."""
import os
import time
import urllib.parse

import httpx

from ... import record
from .common import cache_get, cache_put, http, throttle

BASE = "https://api.semanticscholar.org/graph/v1"
FIELDS = "title,year,venue,authors,externalIds,citationCount"
BATCH = 500
BACKOFF = (2, 5, 10, 20, 30)  # espera (s) depois de cada 429; a busca por título é a mais limitada


def _request(method: str, path: str, **kw) -> httpx.Response:
    """Chamada à API respeitando o intervalo e repetindo em 429; devolve a última resposta."""
    headers = {"x-api-key": os.environ["SEMANTIC_SCHOLAR_API_KEY"]} if os.environ.get("SEMANTIC_SCHOLAR_API_KEY") else {}
    for wait in (*BACKOFF, None):
        throttle("s2", 1.1)
        r = http("semanticscholar", method, BASE + path, headers=headers, timeout=60, **kw)
        if r.status_code != 429 or wait is None or record.replay_now():
            break
        time.sleep(wait)
    return r


def _get(path: str, params: dict, cache_dir, ttl_days: float = 30) -> dict | None:
    key = {"path": path, **params}
    hit = cache_get(cache_dir, "s2", key, ttl_days)
    if hit is not None:
        return hit or None
    r = _request("GET", path, params=params)
    if r.status_code == 429:
        raise RuntimeError("Semantic Scholar: limite de requisições (429) persistente; "
                           + ("chave em uso, tente /verify de novo mais tarde" if os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
                              else "configure SEMANTIC_SCHOLAR_API_KEY"))
    if r.status_code == 404:
        cache_put(cache_dir, "s2", key, {})
        return None
    r.raise_for_status()
    data = r.json()
    cache_put(cache_dir, "s2", key, data)
    return data


def _paths(c) -> list[tuple[str, str]]:
    """(id no formato da API, caminho usado como chave de cache) para os identificadores do artigo."""
    out = []
    if c["doi"]:
        out.append((f"DOI:{c['doi']}", f"/paper/DOI:{urllib.parse.quote(c['doi'], safe='/')}"))
    if c["arxiv_id"]:
        out.append((f"ARXIV:{c['arxiv_id']}", f"/paper/ARXIV:{c['arxiv_id']}"))
    return out


def prefetch(cands, cache_dir, ttl_days: float = 30) -> int:
    """Consulta em lote (até 500 IDs por pedido) e grava no mesmo cache de `lookup`. Devolve quantos IDs resolveu.

    Quem não tem DOI/arXiv ou não é achado por ID continua sendo procurado um a um (por título) em `lookup`.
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
            raise RuntimeError(f"Semantic Scholar: resposta do lote fora do esperado ({len(part)} IDs pedidos)")
        for pid, paper in zip(part, data):
            cache_put(cache_dir, "s2", {"path": todo[pid], "fields": FIELDS}, paper or {})
            found += bool(paper)
    return found


def cached(c, cache_dir, ttl_days: float = 30) -> bool:
    """True se `lookup` responde só com o cache (sem rede)."""
    return any(cache_get(cache_dir, "s2", {"path": path, "fields": FIELDS}, ttl_days) for _, path in _paths(c))


def citations(cands, cache_dir) -> dict[int, int]:
    """{id: citações} dos artigos com DOI ou arXiv ID achados na base (consulta em lote)."""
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
    """c: linha de candidates (doi, arxiv_id, title)."""
    for _, path in _paths(c):
        r = _get(path, {"fields": FIELDS}, cache_dir)
        if r:
            return _norm(r)
    res = _get("/paper/search", {"query": c["title"][:200], "fields": FIELDS, "limit": 3}, cache_dir)
    data = (res or {}).get("data") or []
    return _norm(data[0]) if data else {"found": False}
