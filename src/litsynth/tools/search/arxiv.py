import fcntl
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

from ... import obs, record
from .common import cache_get, cache_put, http

BLOCKED = (403, 429, 503)  # o arXiv bloqueia por IP ou por excesso de requisições; costuma passar com o tempo
WAITS = (30, 90, 240)  # segundos antes de repetir uma requisição bloqueada
INTERVAL = 3.0  # as regras do arXiv: uma requisição a cada 3 s, valendo para todos os processos da máquina
NS = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}


def _last_file() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "litsynth" / "arxiv-last"


def headers() -> dict:
    """User-Agent que identifica o cliente; com ARXIV_CONTACT (e-mail ou URL), o arXiv sabe a quem escrever."""
    contact = os.environ.get("ARXIV_CONTACT", "").strip()
    agent = "litsynth/0.1" + (f" (mailto:{contact})" if "@" in contact else f" ({contact})" if contact else "")
    return {"User-Agent": agent}


def wait_turn(interval: float = INTERVAL) -> None:
    """Espera o intervalo desde a última requisição ao arXiv de qualquer processo (arquivo travado, não só a memória)."""
    if record.replay_now():
        return
    path = _last_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        try:
            last = float(fh.read() or 0)
        except ValueError:
            last = 0.0
        if (wait := interval - (time.time() - last)) > 0:
            time.sleep(wait)
        fh.seek(0)
        fh.truncate()
        fh.write(str(time.time()))


def get(url: str, params: dict, timeout: float = 60) -> httpx.Response:
    """GET na API do arXiv respeitando o intervalo e repetindo, com espera crescente, quando ele bloqueia (403, 429, 503)."""
    for i in range(len(WAITS) + 1):
        wait_turn()
        r = http("arxiv", "GET", url, params=params, timeout=timeout, headers=headers())
        if r.status_code not in BLOCKED or i == len(WAITS):
            return r
        after = r.headers.get("retry-after", "")
        wait = max(float(after), 1) if after.replace(".", "", 1).isdigit() else WAITS[i]
        obs.event("arxiv_blocked", status=r.status_code, wait=wait, attempt=i + 1)
        print(f"  arXiv recusou ({r.status_code}); espero {wait:.0f} s e tento de novo ({i + 1}/{len(WAITS)})", file=sys.stderr, flush=True)
        time.sleep(wait)
    return r  # inalcançável


def search(query: str, cache_dir, max_results: int = 100, ttl_days: float = 7) -> tuple[list[dict], dict]:
    params = {"search_query": f"all:{query}", "max_results": max_results, "sortBy": "relevance"}
    hit = cache_get(cache_dir, "arxiv", params, ttl_days)
    path = ""
    if hit is None:
        r = get("https://export.arxiv.org/api/query", params)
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
