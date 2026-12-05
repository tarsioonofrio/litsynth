"""Finds the address of an institution's proxy in what the institution gives the person: an address, the automatic
configuration (.pac) file, a page or document with the instructions, or its pasted text (user request, 04/12/2026).

Only code reads it, and it only proposes: the proxy password goes to this address, so the person confirms it.
"""
import html
import re
from pathlib import Path
from urllib.parse import urljoin

import httpx

from .. import obs
from .search.common import http

ADDRESS = re.compile(r"^(?:https?://)?((?:[\w-]+\.)+[\w-]+|localhost):(\d{2,5})/?$", re.I)
_PAC_ENTRY = re.compile(r"\b(?:PROXY|HTTPS)\s+((?:[\w-]+\.)+[\w-]+:\d{2,5})")  # upper case, as PAC files write it
_PAC_URL = re.compile(r"""https?://[^\s"'<>()]+?(?:\.pac|\.dat)\b""", re.I)
_HOST = r"((?:[a-z0-9-]+\.){2,}[a-z]{2,}|(?:\d{1,3}\.){3}\d{1,3})"
_WITH_PORT = re.compile(rf"(?<![\w.@/-])(?:https?://)?{_HOST}:(\d{{2,5}})\b", re.I)
# "server: proxy.example.edu ... port: 3128", in the languages of the instructions we have seen
_LABELLED = re.compile(rf"(?:proxy|servidor|server|host|endere[cç]o|address)[^\n]{{0,60}}?(?<![\w.@-]){_HOST}(?![\w.-])"
                       r"[\s\S]{0,120}?\b(?:porta|port|puerto)\b\D{0,20}?(\d{2,5})\b", re.I)
_PORTS = {"80", "808", "3128", "3129", "8000", "8080", "8081", "8888"}
_EZPROXY = re.compile(r"ezproxy|login\?url=|\.idm\.oclc\.org", re.I)
EZPROXY_NOTE = ("these instructions mention EZproxy (access by rewriting the address of each page). litsynth does not use it: it "
                "needs an HTTP proxy with host and port, the institution's VPN, or running inside its network.")
MAX_BYTES = 2_000_000


def address(text: str) -> str:
    """"host:port" if the text is just an address; empty otherwise (a link to a page or file is not one)."""
    text = text.strip()
    m = ADDRESS.match(text)
    return f"{m[1]}:{m[2]}" if m and 0 < int(m[2]) < 65536 else ""


def _local(host: str) -> bool:
    return host.lower() == "localhost" or host.startswith(("127.", "0."))


def in_text(text: str) -> list[str]:
    """Addresses written in a PAC file or in instructions, most reliable first."""
    found = [m[1] for m in _PAC_ENTRY.finditer(text)]
    if "FindProxyForURL" not in text:
        found += [f"{m[1]}:{m[2]}" for m in _LABELLED.finditer(text)]
        found += [f"{m[1]}:{m[2]}" for m in _WITH_PORT.finditer(text) if "proxy" in m[1].lower() or m[2] in _PORTS]
    out: dict[str, None] = {}
    for item in found:
        host, port = item.rsplit(":", 1)
        if not _local(host) and 0 < int(port) < 65536:
            out.setdefault(f"{host.lower()}:{port}")
    return list(out)


def _plain(page: str) -> str:
    page = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)
    page = re.sub(r"(?i)<(br|/p|/li|/tr|/div|/h\d)\b[^>]*>", "\n", page)
    return html.unescape(re.sub(r"<[^>]+>", " ", page))


def _get(url: str) -> str:
    r = http("proxy-instructions", "GET", url, follow_redirects=True, timeout=30)
    r.raise_for_status()
    return r.content[:MAX_BYTES].decode(r.encoding or "utf-8", "replace")


def _read(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        import pymupdf
        with pymupdf.open(path) as doc:
            return "\n".join(page.get_text() for page in doc)
    return path.read_bytes()[:MAX_BYTES].decode("utf-8", "replace")


def discover(source: str) -> tuple[list[tuple[str, str]], list[str]]:
    """([(host:port, where it was read)], notes) from a link, a file or pasted text."""
    source = source.strip().strip("'\"")
    found: dict[str, str] = {}
    notes: list[str] = []

    def add(text: str, where: str) -> None:
        for item in in_text(text):
            found.setdefault(item, where)

    def fetch(url: str) -> str:
        try:
            return _get(url)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            obs.error("proxy.instructions", e, url=url)
            notes.append(f"could not open {url} ({type(e).__name__}); if it only opens inside the institution, save the page or "
                         "file and give its path")
            return ""

    try:
        path = Path(source).expanduser() if "\n" not in source and len(source) < 500 else None
        is_file = bool(path) and path.is_file()
    except OSError:
        is_file = False
    if re.match(r"https?://\S+$", source):
        raw, where = fetch(source), source
    elif is_file:
        try:
            raw, where = _read(path), str(path)
        except Exception as e:  # noqa: BLE001  (a damaged or unreadable document)
            obs.error("proxy.instructions_file", e, path=str(path))
            raw, where = "", str(path)
            notes.append(f"could not read {path} ({type(e).__name__})")
    else:
        raw, where = source, "the text"
    if "FindProxyForURL" in raw:
        add(raw, f"the configuration file {where}")
    else:
        add(_plain(raw), where)
        links = [html.unescape(x) for x in _PAC_URL.findall(raw)]
        if where.startswith("http"):
            links += [urljoin(where, x) for x in re.findall(r"""href=["']([^"']+?\.(?:pac|dat))["']""", raw, re.I)]
        for link in [x for x in dict.fromkeys(links) if x != source][:3]:
            add(fetch(link), f"the configuration file {link}")
    if _EZPROXY.search(raw) or _EZPROXY.search(source):
        notes.append(EZPROXY_NOTE)
    return list(found.items()), notes
