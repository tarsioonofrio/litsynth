"""Crossref REST API (no key). It ranks by relevance and does not understand boolean operators: see `study/ranked.py`."""
import html
import re

from .common import http, throttle

URL = "https://api.crossref.org/works"
UA = {"User-Agent": "litsynth/0.1"}  # no contact e-mail: nothing personal is sent
FIELDS = "DOI,title,abstract,author,issued,container-title"
ROWS = 200


def page(text: str, offset: int = 0, rows: int = ROWS, prefix: str = "", source: str = "crossref") -> tuple[list[dict], int]:
    """One page of the most relevant works for the words in `text`: (items, total matches)."""
    params = {"query.bibliographic": text, "rows": rows, "offset": offset, "select": FIELDS} | ({"filter": f"prefix:{prefix}"} if prefix else {})
    throttle("crossref", 1.0)
    r = http("crossref", "GET", URL, params=params, timeout=90, headers=UA)
    r.raise_for_status()
    m = r.json()["message"]
    return [item(w, source) for w in m.get("items", [])], int(m.get("total-results", 0))


def _plain(text: str) -> str:
    """Crossref titles and abstracts bring markup (JATS, HTML)."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def item(w: dict, source: str = "crossref") -> dict:
    date = ((w.get("issued") or {}).get("date-parts") or [[None]])[0]
    return {"title": _plain((w.get("title") or [""])[0]), "doi": w.get("DOI"), "year": date[0] if date else None,
            "venue": _plain((w.get("container-title") or [""])[0]), "arxiv_id": None, "source": source,
            "abstract": re.sub(r"^Abstract\b[\s.:]*", "", _plain(w.get("abstract"))),
            "authors": "; ".join(" ".join(x for x in (a.get("given"), a.get("family")) if x) or a.get("name", "")
                                 for a in (w.get("author") or [])[:12])}
