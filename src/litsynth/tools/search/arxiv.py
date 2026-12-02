import re
import xml.etree.ElementTree as ET

import httpx

from .common import cache_get, cache_put, http, throttle

NS = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}


def search(query: str, cache_dir, max_results: int = 100, ttl_days: float = 7) -> tuple[list[dict], dict]:
    params = {"search_query": f"all:{query}", "max_results": max_results, "sortBy": "relevance"}
    hit = cache_get(cache_dir, "arxiv", params, ttl_days)
    path = ""
    if hit is None:
        throttle("arxiv", 3.0)
        r = http("arxiv", "GET", "https://export.arxiv.org/api/query", params=params, timeout=60,
                 headers={"User-Agent": "litsynth/0.1"})
        r.raise_for_status()
        hit = {"xml": r.text}
        path = cache_put(cache_dir, "arxiv", params, hit)
    out = parse(hit["xml"])
    return out, {"n": len(out), "cache_path": path, "params": params}


def parse(xml: str) -> list[dict]:
    out = []
    for e in ET.fromstring(xml).findall("a:entry", NS):
        idu = e.findtext("a:id", "", NS)
        m = re.search(r"abs/(.+?)(v\d+)?$", idu)
        doi = (e.findtext("x:doi", "", NS) or "").strip().lower()  # DOI da versão publicada, informado pelos autores
        out.append({"doi": doi if doi and not doi.startswith("10.48550/") else None, "title": " ".join((e.findtext("a:title", "", NS)).split()),
                    "abstract": " ".join((e.findtext("a:summary", "", NS)).split()),
                    "year": int((e.findtext("a:published", "0000", NS))[:4]) or None,
                    "authors": "; ".join(a.findtext("a:name", "", NS) for a in e.findall("a:author", NS)[:12]),
                    "arxiv_id": m.group(1) if m else None, "venue": "arXiv", "source": "arxiv"})
    return out
