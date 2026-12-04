import os

import httpx

from .common import cache_get, cache_put, http, throttle

URL = "https://api.openalex.org/works"
HOW = "set OPENALEX_API_KEY with `litsynth setup` (README, step 4) and reopen litsynth"


def get(params: dict, **kw) -> dict:
    """Queries the API. The key and the email go only into the request (never into the cache or the records)."""
    for name, var in (("mailto", "OPENALEX_EMAIL"), ("api_key", "OPENALEX_API_KEY")):  # its own variable for the email
        if os.environ.get(var):
            params = params | {name: os.environ[var]}
    throttle("openalex", 0.2)
    r = http("openalex", "GET", URL, params=params, **kw)
    if r.status_code in (401, 403):  # "no access" is what classifies the failure as an access one
        why = (HOW if not os.environ.get("OPENALEX_API_KEY") else "check OPENALEX_API_KEY (a new key only works after "
               "being confirmed by email)")
        raise RuntimeError(f"OpenAlex: no access ({r.status_code}{_said(r)}); {why}")
    if r.status_code == 429:
        raise RuntimeError("OpenAlex: daily quota exhausted (429); " + (
            "run again tomorrow" if os.environ.get("OPENALEX_API_KEY") else f"{HOW}, or run again tomorrow"))
    r.raise_for_status()
    return r.json()


def _said(r: httpx.Response) -> str:
    try:
        return f": {str(r.json().get('error'))[:120]}"
    except (ValueError, AttributeError):
        return ""


def _abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = {i: w for w, idx in inv.items() for i in idx}
    return " ".join(pos[i] for i in sorted(pos))


def search(query: str, cache_dir, max_results: int = 200, ttl_days: float = 7) -> tuple[list[dict], dict]:
    params = {"search": query, "per-page": min(max_results, 200), "sort": "relevance_score:desc"}
    hit = cache_get(cache_dir, "openalex", params, ttl_days)
    path = ""
    if hit is None:
        hit = get(params, timeout=60)
        path = cache_put(cache_dir, "openalex", params, hit)
    out = [item(w) for w in hit.get("results", [])]
    return out, {"n": len(out), "cache_path": path, "params": params}


def item(w: dict) -> dict:
    loc = (w.get("primary_location") or {}).get("source") or {}
    arx = next((l.get("landing_page_url", "") for l in w.get("locations", [])
                if "arxiv.org/abs/" in (l.get("landing_page_url") or "")), "")
    return {"title": w.get("title") or "", "doi": w.get("doi"), "year": w.get("publication_year"),
            "venue": loc.get("display_name") or "", "abstract": _abstract(w.get("abstract_inverted_index")),
            "authors": "; ".join(a["author"]["display_name"] for a in w.get("authorships", [])[:12]),
            "arxiv_id": arx.split("arxiv.org/abs/")[-1] if arx else None, "source": "openalex"}
