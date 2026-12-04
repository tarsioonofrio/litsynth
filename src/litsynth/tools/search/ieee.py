"""IEEE Xplore Metadata Search API (needs IEEE_API_KEY). The key goes only into the request, never into messages or records.

The documentation read on 04/12/2026 names the article fields but not the container of the list, and its field for the total
differs from the one in common use: both are accepted, and an unexpected answer is saved and reported, never read as empty.
"""
import json
import os

import httpx

from ... import obs, record
from .common import http, throttle

URL = "https://ieeexploreapi.ieee.org/api/v1/search/articles"
UA = {"User-Agent": "litsynth/0.1"}
ROWS = 200  # maximum of the API


def has_key() -> bool:
    return bool(os.environ.get("IEEE_API_KEY"))


def page(query: str, start: int = 1) -> tuple[list[dict], int]:
    """One page from record `start` (1 is the first): (items, total found)."""
    if not has_key() and not record.replay_now():
        raise RuntimeError("IEEE Xplore: no access (IEEE_API_KEY is not set)")
    params = {"querytext": query, "max_records": ROWS, "start_record": start, "apikey": os.environ.get("IEEE_API_KEY", "")}
    throttle("ieee", 1.0)
    r = http("ieee", "GET", URL, params=params, timeout=90, headers=UA)
    if r.status_code >= 400:
        _fail(r)
    try:
        d = r.json()
        total = int(d["total_records"] if "total_records" in d else d["totalfound"])
        articles = d["articles"] if total >= start else d.get("articles", [])
        return [item(a) for a in articles], total
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        art = obs.capture("ieee-response", {"response.txt": r.text[:200_000]})
        raise RuntimeError(f"IEEE Xplore: unexpected answer ({type(e).__name__}: {e}) [artifacts: {art}]") from e


def _fail(r: httpx.Response) -> None:
    """Errors without the request URL, which carries the key."""
    code = r.headers.get("x-mashery-error-code", "")
    why = r.headers.get("x-error-detail-header", "") or code or " ".join(r.text.split())[:150]
    if "OVER_RATE" in code or "OVER_QPS" in code or r.status_code == 429:
        raise RuntimeError(f"IEEE Xplore: daily quota or rate limit reached ({r.status_code}: {why}); run again later")
    if r.status_code in (401, 403):
        extra = "; a new key only works after IEEE activates it" if "INACTIVE" in code else ""
        raise RuntimeError(f"IEEE Xplore: no access ({r.status_code}: {why}){extra}")
    request = httpx.Request("GET", URL)
    raise httpx.HTTPStatusError(f"IEEE Xplore: error {r.status_code}: {why}", request=request,
                                response=httpx.Response(r.status_code, request=request))


def item(a: dict) -> dict:
    authors = a.get("authors") or []
    if isinstance(authors, dict):
        authors = authors.get("authors") or []
    year = str(a.get("publication_year") or "")[:4]
    return {"title": a.get("title") or "", "doi": a.get("doi"), "year": int(year) if year.isdigit() else None,
            "venue": a.get("publication_title") or "", "abstract": a.get("abstract") or "", "arxiv_id": None, "source": "ieee",
            "authors": "; ".join(x.get("full_name", "") if isinstance(x, dict) else str(x) for x in authors[:12])}
