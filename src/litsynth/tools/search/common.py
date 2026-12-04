"""Common utilities: disk cache by hash, rate limiter, normalization and deduplication."""
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from pathlib import Path

import httpx

from ... import obs, record

_last: dict[str, float] = {}


def http(source: str, method: str, url: str, client=None, **kw) -> httpx.Response:
    """HTTP request with a structured event (status, time, limits) and the error body for diagnostics."""
    if record.replay_now():
        entry, body = record.replay_response(method, url, kw.get("params"), kw.get("json"))
        return httpx.Response(entry["status"], content=body, headers={"content-type": entry.get("content_type") or ""},
                              request=httpx.Request(method, url))
    t = time.time()
    try:
        r = (client or httpx).request(method, url, **kw)
    except httpx.HTTPError as e:
        obs.error(f"http.{source}", e, url=url, params=kw.get("params"), secs=round(time.time() - t, 2))
        record.response(source, method, url, kw.get("params"), kw.get("json"), error=f"{type(e).__name__}: {e}")
        raise
    record.response(source, method, url, kw.get("params"), kw.get("json"), r)
    obs.event("http", source=source, url=url, params=kw.get("params"), status=r.status_code, secs=round(time.time() - t, 2),
              bytes=len(r.content), ctype=r.headers.get("content-type"),
              limits={k: v for k, v in r.headers.items() if re.search(r"ratelimit|retry-after|quota", k, re.I)},
              body=(r.text[:1500] if r.status_code >= 400 else None))
    return r


def throttle(key: str, min_interval: float) -> None:
    if record.replay_now():
        return
    wait = min_interval - (time.time() - _last.get(key, 0.0))
    if wait > 0:
        time.sleep(wait)
    _last[key] = time.time()


def cache_get(cache_dir: Path, source: str, params: dict, ttl_days: float) -> dict | None:
    f = cache_dir / source / (hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:24] + ".json")
    if f.exists() and time.time() - f.stat().st_mtime < ttl_days * 86400:
        try:
            return json.loads(f.read_text())
        except json.JSONDecodeError:
            return None
    return None


def cache_put(cache_dir: Path, source: str, params: dict, payload: dict) -> str:
    d = cache_dir / source
    d.mkdir(parents=True, exist_ok=True)
    f = d / (hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:24] + ".json")
    f.write_text(json.dumps(payload))
    return str(f)


def norm_title(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def norm_doi(d: str | None) -> str | None:
    if not d:
        return None
    d = d.lower().strip()
    d = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", d)
    return d or None


def add_candidates(con: sqlite3.Connection, items: list[dict], ids: list[int] | None = None) -> tuple[int, int]:
    """Inserts, deduplicating by DOI, arXiv ID, EID and normalized title. Returns (new, duplicates).

    If `ids` is given, appends to it the record id of each accepted item."""
    new = dup = 0
    for it in items:
        doi, aid, eid = norm_doi(it.get("doi")), it.get("arxiv_id"), it.get("eid")
        nt = norm_title(it.get("title", ""))
        if not nt:
            continue
        row = None
        for col, val in (("doi", doi), ("arxiv_id", aid), ("eid", eid)):
            if val and not row:
                row = con.execute(f"SELECT id FROM candidates WHERE {col}=?", (val,)).fetchone()
        if not row:
            year = it.get("year")  # without a year (common in reference lists), the title decides by itself
            for r in con.execute("SELECT id, title FROM candidates WHERE ? IS NULL OR year IS ? OR year IS NULL", (year, year)):
                if norm_title(r["title"]) == nt:
                    row = r
                    break
            if row and (kept := con.execute("SELECT duplicate_of FROM preprints WHERE candidate_id=? AND state='merged'",
                                            (row["id"],)).fetchone()):
                row = {"id": kept[0]}  # the record was merged into that of the same article: the new search falls on it
        if row:
            dup += 1
            if ids is not None:
                ids.append(row["id"])
            # fills empty fields of the existing record (e.g. DOI coming from another source)
            for col, val in (("doi", doi), ("arxiv_id", aid), ("eid", eid), ("abstract", it.get("abstract"))):
                if val:
                    con.execute(f"UPDATE candidates SET {col}=? WHERE id=? AND ({col} IS NULL OR {col}='')",
                                (val, row["id"]))
            continue
        cur = con.execute("INSERT INTO candidates(doi,arxiv_id,eid,title,authors,year,venue,abstract,source)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (doi, aid, eid, it["title"], it.get("authors", ""), it.get("year"), it.get("venue", ""),
                     it.get("abstract", ""), it.get("source", "")))
        if ids is not None:
            ids.append(cur.lastrowid)
        new += 1
    con.commit()
    return new, dup
