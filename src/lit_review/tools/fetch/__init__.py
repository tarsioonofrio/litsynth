"""Aquisição de PDFs: arXiv por HTTP; o resto pelo Chrome; por último, preprint no arXiv com o mesmo título."""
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
    """ref: {arxiv_id?, doi?, url?, title?}. Retorna {status, path, source, error}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    aid = arxiv_id_of(ref)
    res = None
    if aid:
        res = fetch_arxiv(aid, out_dir)
        if res["status"] == "ok":
            return res
    if ref.get("url") or (ref.get("doi") and not _ARXIV_DOI.search(ref["doi"])):
        res = agent.fetch(ref, out_dir) if agent else {"status": "pending", "source": "none", "error": "sem agente de navegador"}
        if res["status"] == "ok":
            return res
    res = res or {"status": "pending", "source": "none", "error": "sem DOI/arXiv"}
    if not aid and ref.get("title"):
        found = find_by_title(ref["title"])
        if found:
            alt = fetch_arxiv(found, out_dir)
            if alt["status"] == "ok":
                return alt | {"source": "arxiv-title"}  # preprint: a paginação pode diferir da versão publicada
            res["error"] = f"{res.get('error', '')} | arXiv {found}: {alt.get('error')}"
        else:
            res["error"] = f"{res.get('error', '')} | arXiv: nenhum preprint com o mesmo título"
    return res
