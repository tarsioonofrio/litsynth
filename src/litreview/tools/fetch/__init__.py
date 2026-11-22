"""Aquisição de PDFs: arXiv por HTTP; o resto por agente de visão no Chrome."""
from pathlib import Path

from .arxiv import fetch_arxiv, parse_arxiv_id
from .browser import BrowserAgent
from .validate import validate_pdf


def fetch(ref: dict, out_dir: Path, agent: BrowserAgent | None = None) -> dict:
    """ref: {arxiv_id?, doi?, url?}. Retorna {status, path, source, error}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    aid = ref.get("arxiv_id") or parse_arxiv_id(ref.get("url", ""))
    if aid:
        res = fetch_arxiv(aid, out_dir)
        if res["status"] == "ok":
            return res
    if agent is None:
        return {"status": "pending", "source": "none", "error": "sem agente de navegador"}
    return agent.fetch(ref, out_dir)
