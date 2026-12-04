"""PDF acquisition: arXiv over HTTP; the rest through Chrome; last, an arXiv preprint with the same title."""
import re
from pathlib import Path

from .arxiv import fetch_arxiv, find_by_title, parse_arxiv_id
from .browser import BrowserAgent
from .validate import validate_pdf

_ARXIV_DOI = re.compile(r"10\.48550/arxiv\.(.+)", re.I)


def arxiv_id_of(ref: dict) -> str | None:
    m = _ARXIV_DOI.search(ref.get("doi") or "")
    return ref.get("arxiv_id") or (m.group(1) if m else None) or parse_arxiv_id(ref.get("url") or "")


def fetch(ref: dict, out_dir: Path, agent: BrowserAgent | None = None) -> dict:
    """ref: {arxiv_id?, doi?, url?, title?}. Returns {status, path, source, error}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    aid = arxiv_id_of(ref)
    res = None
    if aid:
        res = fetch_arxiv(aid, out_dir)
        if res["status"] == "ok":
            return res
    if ref.get("url") or (ref.get("doi") and not _ARXIV_DOI.search(ref["doi"])):
        res = agent.fetch(ref, out_dir) if agent else {"status": "pending", "source": "none", "error": "no browser agent"}
        if res["status"] == "ok":
            return res
    res = res or {"status": "pending", "source": "none", "error": "no DOI/arXiv"}
    if not aid and ref.get("title"):
        found = find_by_title(ref["title"])
        if found:
            alt = fetch_arxiv(found, out_dir)
            if alt["status"] == "ok":
                return alt | {"source": "arxiv-title"}  # preprint: pagination may differ from the published version
            res["error"] = f"{res.get('error', '')} | arXiv {found}: {alt.get('error')}"
        else:
            res["error"] = f"{res.get('error', '')} | arXiv: no preprint with the same title"
    return res
