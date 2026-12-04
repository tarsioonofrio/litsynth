import hashlib
import re
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from pathlib import Path

import httpx

from ... import fulltext, obs
from .. import pace
from ..search.arxiv import BLOCKED, NS, PAUSE, get, headers, wait_turn
from ..search.common import http, norm_title
from .validate import validate_pdf

_NEW = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")
_OLD = re.compile(r"([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?")


def parse_arxiv_id(s: str) -> str | None:
    if "arxiv" not in s.lower():
        return None
    m = _NEW.search(s) or _OLD.search(s)
    return m.group(1) if m else None


def find_by_title(title: str, threshold: float = 0.95) -> str | None:
    """arXiv ID of a preprint whose title is practically identical; None if there is none or the query fails."""
    want = norm_title(title)
    if len(want) < 25:  # short titles match different works
        return None
    words = " ".join(want.split()[:20])
    try:
        r = get("https://export.arxiv.org/api/query", {"search_query": f'ti:"{words}"', "max_results": 5})
        r.raise_for_status()
        entries = ET.fromstring(r.text).findall("a:entry", NS)
    except (httpx.HTTPError, ET.ParseError) as e:
        obs.error("fetch.arxiv_title", e, title=title)
        return None
    for e in entries:
        m = re.search(r"abs/(.+?)(v\d+)?$", e.findtext("a:id", "", NS))
        if m and SequenceMatcher(None, want, norm_title(e.findtext("a:title", "", NS))).ratio() >= threshold:
            return m.group(1)
    return None


def fetch_arxiv(arxiv_id: str, out_dir: Path) -> dict:
    if why := pace.paused("arxiv"):
        return {"status": "pending", "source": "arxiv", "error": why}
    wait_turn()
    path = out_dir / f"arxiv_{arxiv_id.replace('/', '_')}.pdf"
    try:
        r = http("arxiv-pdf", "GET", f"https://arxiv.org/pdf/{arxiv_id}", follow_redirects=True, timeout=120,
                 headers=headers())
        if r.status_code in BLOCKED:
            pace.pause("arxiv", PAUSE, f"arXiv refused a PDF ({r.status_code})")
            return {"status": "pending", "source": "arxiv", "error": pace.paused("arxiv")}
        r.raise_for_status()
        path.write_bytes(r.content)
    except httpx.HTTPError as e:
        return {"status": "error", "source": "arxiv", "error": str(e)}
    ok, msg = validate_pdf(path)
    if not ok:
        art = obs.capture(f"arxiv-invalid-{arxiv_id}", {"validate.txt": msg, "head.txt": path.read_bytes()[:600].decode("latin-1", "replace")})
        path.unlink(missing_ok=True)
        return {"status": "invalid", "source": "arxiv", "error": f"{msg} [artifacts: {art}]"}
    fulltext.ensure(str(path))  # HTML of the same version (tables and formulas); optional, failures stay in the log
    return {"status": "ok", "source": "arxiv", "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "detail": msg}
