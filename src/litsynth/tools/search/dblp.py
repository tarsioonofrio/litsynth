"""Publication metadata from the official DBLP search API."""
from __future__ import annotations

import json
import re

import httpx

from ... import obs
from .common import http, throttle

URL = "https://dblp.org/search/publ/api"
UA = {"User-Agent": "litsynth/0.3 (bibliographic metadata research)"}
ROWS = 100
MIN_INTERVAL = 2.0  # DBLP asks automated clients to wait one or two seconds between requests.


def _authors(value) -> str:
    if isinstance(value, dict):
        value = value.get("author") or value.get("authors") or []
    if not isinstance(value, list):
        value = [value] if value else []
    names = []
    for author in value:
        if isinstance(author, dict):
            author = author.get("text") or author.get("name") or ""
        if isinstance(author, str) and (name := " ".join(author.split())):
            names.append(name)
    return "; ".join(names[:30])


def item(info: dict) -> dict:
    """Map one DBLP API `info` object to litsynth's common candidate shape."""
    title = " ".join(str(info.get("title") or "").split())
    if not title:
        raise ValueError("DBLP result has no title")
    year = str(info.get("year") or "")
    match = re.search(r"\b(?:18|19|20)\d{2}\b", year)
    doi = info.get("doi")
    if isinstance(doi, dict):
        doi = doi.get("text")
    return {"title": title, "doi": doi or None, "year": int(match[0]) if match else None,
            "venue": " ".join(str(info.get("venue") or info.get("journal") or "").split()),
            "abstract": "", "arxiv_id": None, "source": "dblp", "authors": _authors(info.get("authors"))}


def page(query: str, pos: int | None = None) -> tuple[list[dict], int, int | None]:
    """One page from the official publication search API: (records, total, next offset)."""
    params = {"q": query, "format": "json", "h": ROWS, "f": pos or 0, "c": 0}
    throttle("dblp", MIN_INTERVAL)
    response = http("dblp", "GET", URL, params=params, timeout=60, headers=UA)
    if response.status_code == 429:
        wait = response.headers.get("Retry-After")
        suffix = f"; Retry-After: {wait}" if wait else ""
        raise RuntimeError(f"DBLP rate limit reached (429{suffix}); automatic retry stopped")
    if response.status_code in (403, 418):
        raise RuntimeError(f"DBLP denied the API request ({response.status_code}); no retry or bypass attempted")
    response.raise_for_status()
    try:
        data = response.json()
        hits = data["result"]["hits"]
        total = int(hits["@total"])
        raw = hits.get("hit", [])
        if isinstance(raw, dict):
            raw = [raw]
        records = [item(hit["info"]) for hit in raw]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        artifact = obs.capture("dblp-search-response", {"response.txt": response.text[:200_000]})
        obs.error("dblp.parse", exc, query=query, status=response.status_code,
                  content_type=response.headers.get("content-type"), artifact=artifact)
        raise RuntimeError(f"DBLP returned an unrecognized search response [artifacts: {artifact}]") from exc
    offset = pos or 0
    if not records and offset < total:
        raise RuntimeError(f"DBLP returned no records at offset {offset} of {total}; search is incomplete")
    next_pos = offset + len(records) if offset + len(records) < total and records else None
    return records, total, next_pos
