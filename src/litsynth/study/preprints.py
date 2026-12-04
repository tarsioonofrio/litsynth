"""arXiv preprints: arXiv only serves to obtain the article; venue, year and DOI come from where it was published.

Queries OpenAlex in batches by the arXiv DOI. Only swaps the metadata when OpenAlex says there is a journal or conference version
with the same title; what was there before is kept in `preprints`, and the arXiv ID stays in the record to find the PDF.
When nothing is found, the record remains a preprint, and that is said.
"""
import difflib
import re
import time

import httpx

from .. import obs
from ..tools.search import openalex
from ..tools.search.common import norm_doi, norm_title, throttle
from .screen import in_years

BATCH, RECHECK_DAYS = 50, 14
ERRORS = (httpx.HTTPError, RuntimeError, ValueError, KeyError)
KINDS = ("journal", "conference", "book series")
SELECT = "id,doi,title,publication_year,type,locations,ids"


def key(value: str | None) -> str:
    """The arXiv ID without address or version: 2401.03462v2 and https://arxiv.org/abs/2401.03462 become 2401.03462."""
    v = re.sub(r"^(https?://)?(www\.)?arxiv\.org/(abs|pdf)/|^arxiv:", "", (value or "").strip().lower())
    return re.sub(r"v\d+$", "", re.sub(r"\.pdf$", "", v))


def venue_of(work: dict) -> dict | None:
    """The publication venue of the work other than arXiv: {venue, year, doi, type}."""
    for loc in work.get("locations") or []:
        source = loc.get("source") or {}
        name = (source.get("display_name") or "").strip()
        if source.get("type") in KINDS and name and "arxiv" not in name.lower():
            doi = norm_doi(work.get("doi"))
            return {"venue": name, "year": work.get("publication_year"), "type": work.get("type") or "",
                    "doi": None if not doi or doi.startswith("10.48550/") else doi}
    return None


def same_title(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, norm_title(a), norm_title(b)).ratio() >= 0.8


def pending(con, ids: list[int] | None = None, force: bool = False) -> list[dict]:
    """arXiv records that still present themselves as preprints and have not been queried recently."""
    fresh = time.time() - RECHECK_DAYS * 86400
    done = {r[0]: r[1] for r in con.execute("SELECT candidate_id, checked FROM preprints")}
    rows = con.execute("SELECT id, arxiv_id, title, year, venue, doi FROM candidates WHERE arxiv_id IS NOT NULL AND arxiv_id!='' "
                       "AND (venue IS NULL OR venue='' OR lower(venue) LIKE 'arxiv%') ORDER BY id").fetchall()
    return [dict(r) for r in rows if (ids is None or r["id"] in ids) and (force or r["id"] not in done or done[r["id"]] < fresh)]


def _save(con, r: dict, state: str, now: dict | None = None, duplicate_of: int | None = None) -> None:
    now = now or {}
    con.execute("INSERT OR REPLACE INTO preprints(candidate_id,state,arxiv_year,arxiv_venue,venue,year,doi,type,duplicate_of,checked) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)", (r["id"], state, r["year"], r["venue"], now.get("venue"), now.get("year"), now.get("doi"),
                                                now.get("type"), duplicate_of, time.time()))


def resolve(con, say=print, ids: list[int] | None = None, force: bool = False) -> dict:
    """Swaps venue, year and DOI of preprints that have a published version. Returns the counts per situation."""
    todo = pending(con, ids, force)
    counts = {"consultados": len(todo), "publicados": 0, "só preprint": 0, "título diferente": 0, "duplicados": 0, "falhou": 0}
    if todo:
        say(f"  looking for the published version of {len(todo)} arXiv preprints (OpenAlex)...")
    for i in range(0, len(todo), BATCH):
        part = todo[i:i + BATCH]
        wanted = {key(r["arxiv_id"]): r for r in part}
        try:
            throttle("openalex", 0.2)
            data = openalex.get({"filter": "doi:" + "|".join(f"10.48550/arxiv.{k}" for k in wanted), "select": SELECT, "per-page": 100},
                                timeout=60)
        except ERRORS as e:  # what came stays; the rest is requested again next time
            obs.error("study.preprints", e, at=i, of=len(todo))
            counts["falhou"] += len(todo) - i
            say(f"  OpenAlex failed on {i} of {len(todo)} ({type(e).__name__}: {str(e)[:120]}); the rest is left for later")
            break
        found = {key((w.get("ids") or {}).get("arxiv")): w for w in data.get("results", [])}
        for k, r in wanted.items():
            work = found.get(k)
            now = venue_of(work) if work else None
            if not now:
                _save(con, r, "preprint")
                counts["só preprint"] += 1
            elif not same_title(r["title"], work.get("title") or ""):
                _save(con, r, "title-differs", now)
                counts["título diferente"] += 1
            else:
                other = con.execute("SELECT id FROM candidates WHERE doi=? AND id!=?", (now["doi"], r["id"])).fetchone() if now["doi"] else None
                _save(con, r, "published", now, other["id"] if other else None)
                con.execute("UPDATE candidates SET venue=?, year=COALESCE(?, year), doi=CASE WHEN ? IS NULL THEN doi ELSE ? END WHERE id=?",
                            (now["venue"], now["year"], None if other else now["doi"], None if other else now["doi"], r["id"]))
                counts["publicados"] += 1
                counts["duplicados"] += bool(other)
        con.commit()
    return counts


def describe(counts: dict) -> str:
    if not counts["consultados"]:
        return "no preprint to query."
    text = (f"{counts['publicados']} of {counts['consultados']} have a published version (venue, year and DOI become those of it); "
            f"{counts['só preprint']} remain as preprints")
    if counts["título diferente"]:
        text += f"; {counts['título diferente']} did not match the title and stayed as they were"
    if counts["duplicados"]:
        text += f"; {counts['duplicados']} already exist in the database with the published DOI (see `study resolve`)"
    if counts["falhou"]:
        text += f"; {counts['falhou']} were not queried because of a network failure"
    return text + "."


def effect(con, p) -> list[str]:
    """What the swap changed for the study: years and the year range of the protocol. Read only."""
    rows = con.execute("SELECT c.id, c.title, c.venue, p.arxiv_year, p.year, p.duplicate_of FROM preprints p JOIN candidates c "
                       "ON c.id=p.candidate_id WHERE p.state='published'").fetchall()
    moved = [r for r in rows if r["arxiv_year"] != r["year"] and r["year"]]
    into = [r for r in moved if in_years(p, r["year"]) and not in_years(p, r["arxiv_year"])]
    out = [r for r in moved if in_years(p, r["arxiv_year"]) and not in_years(p, r["year"])]
    lines = [f"Preprints with a published version: {len(rows)}; changed year: {len(moved)} "
             f"(enter the range {p.year_from or '…'}–{p.year_to or '…'}: {len(into)}; leave it: {len(out)})."]
    lines += [f"  enters: #{r['id']} {r['arxiv_year']} -> {r['year']} {r['venue'][:40]} | {r['title'][:60]}" for r in into[:8]]
    lines += [f"  leaves: #{r['id']} {r['arxiv_year']} -> {r['year']} {r['venue'][:40]} | {r['title'][:60]}" for r in out[:8]]
    if merged := con.execute("SELECT count(*) FROM preprints WHERE state='merged'").fetchone()[0]:
        lines.append(f"{merged} records were merged into that of the same article (same DOI) and left the studies.")
    if dup := [r for r in rows if r["duplicate_of"]]:
        lines.append(f"{len(dup)} already exist in the database with the same published DOI (duplicate record of the same article; "
                     "`study resolve --merge` merges them):")
        lines += [f"  #{r['id']} repeats #{r['duplicate_of']}: {r['title'][:70]}" for r in dup[:8]]
    return lines


def _work_done(con, cid: int) -> int:
    """How much work is already saved in this record: decisions, answers, PDF and excerpts."""
    return sum(con.execute(q, (cid,)).fetchone()[0] for q in (
        "SELECT count(*) FROM decisions WHERE candidate_id=?", "SELECT count(*) FROM answers WHERE candidate_id=?",
        "SELECT count(*) FROM pdfs WHERE candidate_id=? AND status='ok'", "SELECT count(*) FROM chunks WHERE candidate_id=?"))


def merge(con, say=print) -> list[tuple[int, int]]:
    """Merges records of the same article (preprint and published version with the same DOI). The one with more saved work stays
    (on a tie: the one not from arXiv); it receives the identifiers and searches of the other, which leaves the studies but is not
    deleted. [(stays, leaves)]."""
    done = []
    for r in con.execute("SELECT candidate_id, duplicate_of FROM preprints WHERE state='published' AND duplicate_of IS NOT NULL").fetchall():
        a, b = r["candidate_id"], r["duplicate_of"]
        keep, drop = (a, b) if _work_done(con, a) > _work_done(con, b) else (b, a)
        ours, theirs = (dict(con.execute("SELECT * FROM candidates WHERE id=?", (x,)).fetchone()) for x in (keep, drop))
        con.execute("UPDATE candidates SET doi=NULL, arxiv_id=NULL, eid=NULL WHERE id=?", (drop,))  # the identifiers pass to the one that stays
        published = con.execute("SELECT venue, year FROM preprints WHERE candidate_id=?", (a,)).fetchone()
        for col in ("doi", "arxiv_id", "eid", "authors", "abstract"):
            if theirs[col] and not (ours[col] or "").strip():
                con.execute(f"UPDATE candidates SET {col}=? WHERE id=?", (theirs[col], keep))
        if keep == a and not ours["doi"]:
            con.execute("UPDATE candidates SET doi=(SELECT doi FROM preprints WHERE candidate_id=?) WHERE id=?", (a, keep))
        if keep == a and published and published["venue"]:  # the publication record already brings its own venue
            con.execute("UPDATE candidates SET venue=?, year=COALESCE(?, year) WHERE id=?", (published["venue"], published["year"], keep))
        con.execute("INSERT OR IGNORE INTO hits(run_id,candidate_id) SELECT run_id, ? FROM hits WHERE candidate_id=?", (keep, drop))
        con.execute("DELETE FROM hits WHERE candidate_id=?", (drop,))
        con.execute("INSERT OR IGNORE INTO snow_links(run_id,candidate_id) SELECT run_id, ? FROM snow_links WHERE candidate_id=?", (keep, drop))
        con.execute("DELETE FROM snow_links WHERE candidate_id=?", (drop,))
        con.execute("INSERT OR REPLACE INTO preprints(candidate_id,state,duplicate_of,checked) VALUES(?,?,?,?)",
                    (drop, "merged", keep, time.time()))
        if keep == a:  # the one that stays is no longer "duplicate of" anyone
            con.execute("UPDATE preprints SET duplicate_of=NULL WHERE candidate_id=?", (keep,))
        done.append((keep, drop))
    con.commit()
    if done:
        say(f"  {len(done)} records of the same article merged (the one that leaves exits the studies; nothing was deleted).")
    return done
