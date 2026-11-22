import hashlib
import re
import time
from pathlib import Path

import httpx

from ... import obs
from ..search.common import http
from .validate import validate_pdf

_NEW = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")
_OLD = re.compile(r"([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?")
_last = 0.0


def parse_arxiv_id(s: str) -> str | None:
    if "arxiv" not in s.lower():
        return None
    m = _NEW.search(s) or _OLD.search(s)
    return m.group(1) if m else None


def fetch_arxiv(arxiv_id: str, out_dir: Path) -> dict:
    global _last
    wait = 3.0 - (time.time() - _last)  # arXiv pede ≥3 s entre requisições
    if wait > 0:
        time.sleep(wait)
    _last = time.time()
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
    return {"status": "ok", "source": "arxiv", "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "detail": msg}
