"""PDF acquisition: arXiv over HTTP; the rest through Chrome; last, an arXiv preprint with the same title."""
import re
from pathlib import Path
from urllib.parse import urlsplit

from .. import pace, proxy
from .arxiv import fetch_arxiv, find_by_title, parse_arxiv_id
from .browser import BrowserAgent
from .validate import validate_pdf

_ARXIV_DOI = re.compile(r"10\.48550/arxiv\.(.+)", re.I)


# publisher websites that are only opened when the person asked for that publisher as a source (user request, 04/12/2026)
PUBLISHERS = {"ieee": ("IEEE Xplore", ("10.1109/", "10.23919/"), "ieeexplore.ieee.org"),
              "acm": ("ACM Digital Library", ("10.1145/", "10.5555/"), "dl.acm.org")}
NOT_ASKED = "publisher website not opened"
# seconds between two downloads from the same publisher (IEEE and ACM: user request, 04/12/2026), and the pause after a refusal
INTERVALS = {"ieee": 30.0, "acm": 30.0}
OTHER_INTERVAL = 5.0
PAUSE = 6 * 3600


def publisher_of(ref: dict) -> str | None:
    doi = (ref.get("doi") or "").strip().lower()
    host = (urlsplit(ref.get("url") or "").hostname or "").lower()
    for source, (_, prefixes, site) in PUBLISHERS.items():
        if doi.startswith(prefixes) or host == site or (source == "acm" and host == "www." + site):
            return source
    return None


def arxiv_id_of(ref: dict) -> str | None:
    m = _ARXIV_DOI.search(ref.get("doi") or "")
    return ref.get("arxiv_id") or (m.group(1) if m else None) or parse_arxiv_id(ref.get("url") or "")


def _from_publisher(ref: dict, house: str | None, out_dir: Path, agent) -> dict:
    """One visit to the publisher's website, spaced from the previous one; a refusal pauses that publisher."""
    name = house or (ref.get("doi") or urlsplit(ref.get("url") or "").hostname or "other").split("/")[0].lower()
    key = f"site-{name}"
    if why := pace.paused(key):
        return {"status": "pending", "source": "none", "error": why}
    pace.wait(key, INTERVALS.get(house, OTHER_INTERVAL))
    try:
        res = agent.fetch(ref | ({"careful": True} if house else {}), out_dir)  # careful: no browsing agent on IEEE and ACM
    finally:
        pace.mark(key)
    denied = res.get("denied")
    if denied and (house or denied in (429, "captcha")):  # elsewhere a 403 is usually just an article without access
        pace.pause(key, PAUSE, f"the publisher refused a download ({denied})")
    return res


def fetch(ref: dict, out_dir: Path, agent: BrowserAgent | None = None, publishers: tuple[str, ...] = ()) -> dict:
    """ref: {arxiv_id?, doi?, url?, title?}. Returns {status, path, source, error}.
    `publishers`: those ("ieee", "acm") the person asked for as a source; the websites of the others are not opened."""
    out_dir.mkdir(parents=True, exist_ok=True)
    aid = arxiv_id_of(ref)
    res = None
    if aid:
        res = fetch_arxiv(aid, out_dir)
        if res["status"] == "ok":
            return res
    house = publisher_of(ref)
    if house and (house not in publishers or not proxy.configured()):
        res = {"status": "pending", "source": "none",
               "error": f"{NOT_ASKED}: {PUBLISHERS[house][0]} was not opened (it takes {house} as a source and a configured proxy); "
                        "download it by hand"}
    elif ref.get("url") or (ref.get("doi") and not _ARXIV_DOI.search(ref["doi"])):
        res = _from_publisher(ref, house, out_dir, agent) if agent else {"status": "pending", "source": "none",
                                                                          "error": "no browser agent"}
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
