import os

import httpx

from .common import cache_get, cache_put, http, throttle


def _abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = {i: w for w, idx in inv.items() for i in idx}
    return " ".join(pos[i] for i in sorted(pos))


def search(query: str, cache_dir, max_results: int = 200, ttl_days: float = 7) -> tuple[list[dict], dict]:
    params = {"search": query, "per-page": min(max_results, 200), "sort": "relevance_score:desc"}
    mail = os.environ.get("OPENALEX_EMAIL")  # opcional ("polite pool"); variável própria: não reutiliza e-mails de outros serviços
    if mail:
        params["mailto"] = mail
    hit = cache_get(cache_dir, "openalex", params, ttl_days)
    path = ""
    if hit is None:
        throttle("openalex", 0.2)
        r = http("openalex", "GET", "https://api.openalex.org/works", params=params, timeout=60)
        r.raise_for_status()
        hit = r.json()
        path = cache_put(cache_dir, "openalex", params, hit)
    out = []
    for w in hit.get("results", []):
        loc = (w.get("primary_location") or {}).get("source") or {}
        arx = next((l.get("landing_page_url", "") for l in w.get("locations", [])
                    if "arxiv.org/abs/" in (l.get("landing_page_url") or "")), "")
        out.append({"title": w.get("title") or "", "doi": w.get("doi"), "year": w.get("publication_year"),
                    "venue": loc.get("display_name") or "", "abstract": _abstract(w.get("abstract_inverted_index")),
                    "authors": "; ".join(a["author"]["display_name"] for a in w.get("authorships", [])[:12]),
                    "arxiv_id": arx.split("arxiv.org/abs/")[-1] if arx else None, "source": "openalex"})
    return out, {"n": len(out), "cache_path": path, "params": params}
