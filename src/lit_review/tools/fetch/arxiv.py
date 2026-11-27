import hashlib
import re
import time
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from pathlib import Path

import httpx

from ... import fulltext, obs
from ..search.arxiv import NS
from ..search.common import http, norm_title
from .validate import validate_pdf

_NEW = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")
_OLD = re.compile(r"([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?")
_last = 0.0


def parse_arxiv_id(s: str) -> str | None:
    if "arxiv" not in s.lower():
        return None
    m = _NEW.search(s) or _OLD.search(s)
    return m.group(1) if m else None


def _wait() -> None:
    global _last
    wait = 3.0 - (time.time() - _last)  # arXiv pede ≥3 s entre requisições
    if wait > 0:
        time.sleep(wait)
    _last = time.time()


def find_by_title(title: str, threshold: float = 0.95) -> str | None:
    """arXiv ID de um preprint cujo título é praticamente idêntico; None se não houver ou se a consulta falhar."""
    want = norm_title(title)
    if len(want) < 25:  # títulos curtos casam com trabalhos diferentes
        return None
    words = " ".join(want.split()[:20])
    _wait()
    try:
        r = http("arxiv", "GET", "https://export.arxiv.org/api/query", params={"search_query": f'ti:"{words}"', "max_results": 5},
                 timeout=60, headers={"User-Agent": "lit-review/0.1"})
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
    _wait()
    path = out_dir / f"arxiv_{arxiv_id.replace('/', '_')}.pdf"
    try:
        r = http("arxiv-pdf", "GET", f"https://arxiv.org/pdf/{arxiv_id}", follow_redirects=True, timeout=120,
                 headers={"User-Agent": "lit-review/0.1"})
        r.raise_for_status()
        path.write_bytes(r.content)
    except httpx.HTTPError as e:
        return {"status": "error", "source": "arxiv", "error": str(e)}
    ok, msg = validate_pdf(path)
    if not ok:
        art = obs.capture(f"arxiv-invalid-{arxiv_id}", {"validate.txt": msg, "head.txt": path.read_bytes()[:600].decode("latin-1", "replace")})
        path.unlink(missing_ok=True)
        return {"status": "invalid", "source": "arxiv", "error": f"{msg} [artefatos: {art}]"}
    fulltext.ensure(str(path))  # HTML da mesma versão (tabelas e fórmulas); opcional, falhas ficam no log
    return {"status": "ok", "source": "arxiv", "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "detail": msg}
