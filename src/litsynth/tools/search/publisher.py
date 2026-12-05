"""Bibliographic metadata from IEEE Xplore and the ACM Digital Library search pages.

This is a best-effort HTML scraper: publishers can change their page markup at any time. It
does not log in, bypass challenges, or retry access denials. Search results remain recorded
as candidate metadata; raw page responses are excluded from study packages.
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from ... import obs
from .. import pace
from .common import http, throttle

UA = {"User-Agent": "litsynth/0.3 (bibliographic metadata research)"}
PAGE_SIZE = {"ieee": 25, "acm": 50}
MIN_INTERVAL = {"ieee": 120.0, "acm": 30.0}  # seconds between search pages (ACM: user request, 04/12/2026)
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>?#]+", re.I)


def _clean(value) -> str:
    if isinstance(value, (int, float)):
        return str(value)
    return " ".join(re.sub(r"<[^>]+>", " ", str(value or "")).split())


def _authors(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        value = value.get("authors") or value.get("author") or value.get("name") or []
    if not isinstance(value, list):
        return ""
    names = []
    for author in value:
        if isinstance(author, dict):
            author = (author.get("full_name") or author.get("fullName") or author.get("name")
                      or author.get("displayName") or author.get("authorName") or "")
        if name := _clean(author):
            names.append(name)
    return "; ".join(names[:30])


def _record(obj: dict, source: str) -> dict | None:
    norm = {re.sub(r"[^a-z]", "", str(k).lower()): v for k, v in obj.items()}
    title = _clean(next((norm[k] for k in ("title", "name", "documenttitle", "articletitle", "papertitle") if norm.get(k)), ""))
    if not title:
        return None
    doi = _clean(next((norm[k] for k in ("doi", "digitalobjectidentifier") if norm.get(k)), ""))
    if not doi:
        for v in obj.values():
            if isinstance(v, str) and (m := DOI_RE.search(v)):
                doi = m[0].rstrip(".,;)")
                break
    year_text = _clean(next((norm[k] for k in ("publicationyear", "year", "publicationdate", "datepublished", "date") if norm.get(k)), ""))
    year_match = re.search(r"\b(18\d\d|19\d\d|20\d\d)\b", year_text)
    authors = next((norm[k] for k in ("authors", "author", "authornames", "creator") if norm.get(k)), "")
    venue = _clean(next((norm[k] for k in ("publicationtitle", "publicationname", "journal", "booktitle", "venue", "publication")
                         if norm.get(k)), ""))
    abstract = _clean(next((norm[k] for k in ("abstract", "description", "dcdescription") if norm.get(k)), ""))
    return {"title": title, "doi": doi or None, "year": int(year_match[1]) if year_match else None,
            "venue": venue, "abstract": abstract, "arxiv_id": None, "source": source, "authors": _authors(authors)}


class _Node:
    def __init__(self, tag="", attrs=(), parent=None):
        self.tag, self.attrs, self.children = tag, dict(attrs), []
        self.parent = parent

    def text(self) -> str:
        return " ".join((self.attrs.get("aria-label", ""), self.attrs.get("title", ""),
                         " ".join(c.text() if isinstance(c, _Node) else c for c in self.children))).strip()


class _Tree(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.stack = [self.root]
        self.scripts: list[tuple[dict, str]] = []
        self._script_attrs = None
        self._script = []

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag == "script":
            self._script_attrs, self._script = node.attrs, []
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if tag == "script" and self._script_attrs is not None:
            self.scripts.append((self._script_attrs, "".join(self._script)))
            self._script_attrs = None
            self._script = []
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)
        if self._script_attrs is not None:
            self._script.append(data)


def _walk(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _json_records(tree: _Tree, source: str) -> tuple[list[dict], int | None]:
    records, total = [], None
    for attrs, content in tree.scripts:
        kind = (attrs.get("type") or "").lower()
        if kind == "application/ld+json" or attrs.get("id", "").lower() in ("__next_data__", "initial-state") or "json" in kind:
            try:
                data = json.loads(content)
            except (json.JSONDecodeError, ValueError):
                continue
            for obj in _walk(data):
                if total is None:
                    for key, val in obj.items():
                        if re.sub(r"[^a-z]", "", key.lower()) in ("total", "totalcount", "totalresults", "totalrecords", "resultcount", "numberofitems"):
                            try:
                                total = int(val)
                                break
                            except (ValueError, TypeError):
                                continue
                if item := _record(obj, source):
                    records.append(item)
    return records, total


def _elements(node: _Node):
    for child in node.children:
        if isinstance(child, _Node):
            yield child
            yield from _elements(child)


def _html_records(tree: _Tree, source: str) -> list[dict]:
    out = []
    for node in _elements(tree.root):
        if node.tag != "a" or not node.attrs.get("href"):
            continue
        href = node.attrs["href"]
        doi_match = DOI_RE.search(href)
        # IEEE result links carry a document number; ACM links carry a DOI.
        if not doi_match and not (source == "ieee" and re.search(r"/document/\d+", href)):
            continue
        title = _clean(node.text())
        if not title or len(title) < 8:
            continue
        parent = node
        for _ in range(6):
            if parent.parent is None:
                break
            parent = parent.parent
            candidates = [n for n in _elements(parent) if n.tag == "a"]
            klass = parent.attrs.get("class", "").lower()
            if len(candidates) > 1 or any(token in klass for token in ("result", "issue-item", "article")):
                break
        text = parent.text()
        year = re.search(r"\b(18\d\d|19\d\d|20\d\d)\b", text)
        doi_match = doi_match or DOI_RE.search(text)
        doi = doi_match[0].rstrip(".,;)") if doi_match else None
        fields = list(_elements(parent))
        def labeled(*words):
            return next((_clean(element.text()) for element in fields
                         if any(word in element.attrs.get("class", "").lower() for word in words)
                         and _clean(element.text())), "")
        authors = labeled("author", "creator")
        venue = labeled("publication", "journal", "conference", "venue")
        abstract = labeled("abstract", "description")
        out.append({"title": title, "doi": doi, "year": int(year[1]) if year else None,
                    "venue": venue, "abstract": abstract, "arxiv_id": None, "source": source, "authors": authors})
    return out


def parse(content: bytes | str, source: str) -> tuple[list[dict], int]:
    """Extract result metadata from a publisher HTML page; raise on blocked or unrecognized pages."""
    text = content.decode("utf-8", "replace") if isinstance(content, bytes) else content
    tree = _Tree()
    tree.feed(text)
    items, total = _json_records(tree, source)
    if not items:
        items = _html_records(tree, source)
    # Deduplicate duplicate JSON-LD/state representations on the same page.
    unique = {}
    for item in items:
        key = (item.get("doi") or "", item["title"].casefold())
        unique.setdefault(key, item)
    items = list(unique.values())
    if total is None:
        visible = tree.root.text()
        match = (re.search(r"\b(?:of|out of)\s+([\d,]+)\s+(?:results|result|records|articles)\b", visible, re.I)
                 or re.search(r"\b([\d,]+)\s+(?:results|result|records|articles)\b", visible, re.I))
        if not match:
            raise ValueError("publisher search page did not expose its total result count; refusing to assume the page is complete")
        total = int(match[1].replace(",", ""))
    if not items and total:
        raise ValueError(f"publisher page reports {total} results but yielded no records")
    if not items and total == 0 and re.search(r"\b0\s+(?:results|result|records|articles)\b", text, re.I):
        return [], 0
    if not items and re.search(r"captcha|robot|access denied|temporarily blocked|verify you are human", text, re.I):
        raise RuntimeError("publisher denied automated access or presented a challenge; no bypass was attempted")
    if not items:
        raise ValueError("unrecognized publisher search page")
    return items, total


def _url(source: str, query: str, pos: int | None, year_from: int | None, year_to: int | None) -> str:
    from ...study.manual import search_url

    base = search_url(source, query, year_from, year_to)
    parts = urlsplit(base)
    params = dict(parse_qsl(parts.query))
    if source == "ieee":
        params["pageNumber"] = str(pos or 1)
        params["rowsPerPage"] = str(PAGE_SIZE[source])
    else:
        params["pageSize"] = str(PAGE_SIZE[source])
        params["startPage"] = str(pos or 0)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


def page(source: str, query: str, pos: int | None = None, year_from: int | None = None,
         year_to: int | None = None) -> tuple[list[dict], int, int | None]:
    """Return one result page and the next page number, without bypassing access controls."""
    if source not in ("ieee", "acm"):
        raise ValueError(f"unsupported publisher: {source}")
    url = _url(source, query, pos, year_from, year_to)
    if why := pace.paused(f"site-{source}"):
        raise RuntimeError(f"{source}: no access; {why}")
    throttle(f"publisher-{source}", MIN_INTERVAL[source])
    response = http(source, "GET", url, timeout=60, follow_redirects=True, headers=UA)
    if response.status_code in (401, 403, 418, 429):
        pace.pause(f"site-{source}", 6 * 3600, f"the search page was refused ({response.status_code})")
    if response.status_code in (401, 403):
        raise RuntimeError(f"{source}: no access ({response.status_code}); publisher denied automated access, no bypass attempted")
    if response.status_code == 429:
        raise RuntimeError(f"{source}: daily quota or rate limit reached (429); no retry or bypass attempted")
    if response.status_code >= 400:
        response.raise_for_status()
    try:
        items, total = parse(response.content, source)
    except (ValueError, RuntimeError) as exc:
        artifact = obs.capture(f"{source}-search-page", {"response.html": response.text[:200_000]})
        obs.error("publisher.parse", exc, source=source, query=query, status=response.status_code,
                  url=url, content_type=response.headers.get("content-type"), artifact=artifact)
        raise type(exc)(f"{exc} [artifacts: {artifact}]") from exc
    page_no = pos or (1 if source == "ieee" else 0)
    next_pos = page_no + 1 if ((page_no * PAGE_SIZE[source] < total) if source == "ieee"
                               else ((page_no + 1) * PAGE_SIZE[source] < total)) else None
    return items, total, next_pos
