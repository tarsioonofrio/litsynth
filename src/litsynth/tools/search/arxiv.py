import fcntl
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

from ... import obs, record
from .. import pace
from .common import cache_get, cache_put, http

BLOCKED = (403, 429, 503)  # arXiv blocks by IP or for too many requests; it usually passes with time
WAITS = (30, 90, 240)  # seconds before retrying a blocked request
INTERVAL = 3.0  # arXiv rules: one request every 3 s, for all processes on the machine (API, PDF and HTML together)
PAUSE = 3600  # after a refusal that did not pass with the retries, or of a PDF or HTML page
NS = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}


def _last_file() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "litsynth" / "arxiv-last"


def headers() -> dict:
    """User-Agent that identifies the client; with ARXIV_CONTACT (email or URL), arXiv knows whom to write to."""
    contact = os.environ.get("ARXIV_CONTACT", "").strip()
    agent = "litsynth/0.1" + (f" (mailto:{contact})" if "@" in contact else f" ({contact})" if contact else "")
    return {"User-Agent": agent}


def wait_turn(interval: float = INTERVAL) -> None:
    """Waits the interval since the last request to arXiv from any process (locked file, not just memory)."""
    if record.replay_now():
        return
    path = _last_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        try:
            last = float(fh.read() or 0)
        except ValueError:
            last = 0.0
        if (wait := interval - (time.time() - last)) > 0:
            time.sleep(wait)
        fh.seek(0)
        fh.truncate()
        fh.write(str(time.time()))


def get(url: str, params: dict, timeout: float = 60) -> httpx.Response:
    """GET on the arXiv API respecting the interval and retrying, with a growing wait, when it blocks (403, 429, 503)."""
    if why := pace.paused("arxiv"):
        obs.event("arxiv_not_asked", why=why)
        return httpx.Response(429, text=why, request=httpx.Request("GET", url, params=params))
    for i in range(len(WAITS) + 1):
        wait_turn()
        r = http("arxiv", "GET", url, params=params, timeout=timeout, headers=headers())
        if r.status_code not in BLOCKED or i == len(WAITS):
            if r.status_code in BLOCKED:
                pace.pause("arxiv", PAUSE, f"arXiv refused {len(WAITS) + 1} times in a row ({r.status_code})")
            return r
        after = r.headers.get("retry-after", "")
        wait = max(float(after), 1) if after.replace(".", "", 1).isdigit() else WAITS[i]
        obs.event("arxiv_blocked", status=r.status_code, wait=wait, attempt=i + 1)
        print(f"  arXiv refused ({r.status_code}); waiting {wait:.0f} s before trying again ({i + 1}/{len(WAITS)})", file=sys.stderr, flush=True)
        time.sleep(wait)
    return r  # unreachable


def search(query: str, cache_dir, max_results: int = 100, ttl_days: float = 7) -> tuple[list[dict], dict]:
    params = {"search_query": f"all:{query}", "max_results": max_results, "sortBy": "relevance"}
    hit = cache_get(cache_dir, "arxiv", params, ttl_days)
    path = ""
    if hit is None:
        r = get("https://export.arxiv.org/api/query", params)
        r.raise_for_status()
        hit = {"xml": r.text}
        path = cache_put(cache_dir, "arxiv", params, hit)
    out = parse(hit["xml"])
    return out, {"n": len(out), "cache_path": path, "params": params}


def parse(xml: str) -> list[dict]:
    out = []
    for e in ET.fromstring(xml).findall("a:entry", NS):
        idu = e.findtext("a:id", "", NS)
        m = re.search(r"abs/(.+?)(v\d+)?$", idu)
        doi = (e.findtext("x:doi", "", NS) or "").strip().lower()  # DOI of the published version, reported by the authors
        out.append({"doi": doi if doi and not doi.startswith("10.48550/") else None, "title": " ".join((e.findtext("a:title", "", NS)).split()),
                    "abstract": " ".join((e.findtext("a:summary", "", NS)).split()),
                    "year": int((e.findtext("a:published", "0000", NS))[:4]) or None,
                    "authors": "; ".join(a.findtext("a:name", "", NS) for a in e.findall("a:author", NS)[:12]),
                    "arxiv_id": m.group(1) if m else None, "venue": "arXiv", "source": "arxiv"})
    return out
