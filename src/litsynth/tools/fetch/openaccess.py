"""Open copies of an article, found by DOI in OpenAlex and Semantic Scholar. For IEEE and ACM works they come before the
publisher (user decision, 05/12/2026). The addresses come from outside: only public web addresses are followed, and never
into those publishers' websites."""
import hashlib
import ipaddress
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from ... import obs
from .. import pace
from ..search import openalex, semanticscholar
from ..search.common import http
from .validate import validate_pdf

PUBLISHER_SITES = ("ieee.org", "acm.org", "doi.org")
INTERVAL = 5.0
PAUSE = 6 * 3600
PUBLISHED = "publishedVersion"


def allowed(url: str) -> str:
    """The host, if the address may be requested; empty otherwise."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or "." not in host or host.endswith((".local", ".internal")):
        return ""
    if any(host == s or host.endswith("." + s) for s in PUBLISHER_SITES):
        return ""
    try:
        return host if ipaddress.ip_address(host).is_global else ""
    except ValueError:  # a name, not a number
        return host


def locations(doi: str) -> list[tuple[str, str]]:
    """[(address of a PDF, version)], without repetitions."""
    found: dict[str, str] = {}
    try:
        if not any(c in doi for c in "|,"):
            works = openalex.get({"filter": f"doi:{doi}", "select": "locations"}, timeout=60).get("results") or []
            for loc in (works[0].get("locations") or []) if works else []:
                if loc.get("is_oa") and loc.get("pdf_url"):
                    found.setdefault(loc["pdf_url"], loc.get("version") or "")
    except (httpx.HTTPError, RuntimeError, ValueError, KeyError, AttributeError) as e:
        obs.error("fetch.open.openalex", e, doi=doi)
    try:
        r = semanticscholar._request("GET", f"/paper/DOI:{doi}", params={"fields": "openAccessPdf"})
        if r.status_code == 200 and (url := (r.json().get("openAccessPdf") or {}).get("url")):
            found.setdefault(url, "")
    except (httpx.HTTPError, RuntimeError, ValueError, AttributeError) as e:
        obs.error("fetch.open.semanticscholar", e, doi=doi)
    return [(url, version) for url, version in found.items() if allowed(url)]


def _download(url: str, path: Path) -> str:
    """Empty when a valid PDF was saved; otherwise why not. Redirects are followed one at a time, checking each address."""
    for _ in range(5):
        host = allowed(url)
        if not host:
            return "it leads to a publisher or to a non-public address: not followed"
        key = f"oa-{host}"
        if why := pace.paused(key):
            return why
        pace.wait(key, INTERVAL)
        try:
            r = http("open-pdf", "GET", url, follow_redirects=False, timeout=90)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            return f"{host}: {type(e).__name__}"
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
            url = urljoin(url, r.headers["location"])
            continue
        if r.status_code == 429:
            pace.pause(key, PAUSE, f"{host} refused a download (429)")
        if r.status_code != 200:
            return f"{host}: HTTP {r.status_code}"
        path.write_bytes(r.content)
        ok, msg = validate_pdf(path)
        if ok:
            return ""
        art = obs.capture("open-invalid-pdf", {"validate.txt": msg, "head.txt": path.read_bytes()[:600].decode("latin-1", "replace")})
        path.unlink(missing_ok=True)
        return f"{host}: {msg} [artifacts: {art}]"
    return "too many redirects"


def fetch_open(doi: str, out_dir: Path) -> dict:
    path = out_dir / f"oa_{hashlib.sha256(doi.lower().encode()).hexdigest()[:16]}.pdf"
    why = []
    for url, version in locations(doi)[:4]:
        problem = _download(url, path)
        if not problem:
            return {"status": "ok", "source": "open-access" if version == PUBLISHED else "open-access-copy", "path": str(path),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        why.append(problem)
    return {"status": "pending", "source": "none", "error": "open copies: " + ("; ".join(why) or "none found")}
