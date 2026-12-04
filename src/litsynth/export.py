"""Exports the result: CSVs, BibTeX and a traceable markdown report (evidence with quote and page)."""
import csv
import re
import unicodedata
from pathlib import Path

from . import report_html
from .agents import advisor
from .verify import status_map


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()


def bibkey(c) -> str:
    first = (c["authors"] or "").split(";")[0].strip()
    if "," in first:
        sur = first.split(",")[0]
    elif re.match(r"^\S+ [A-Z]\.?$", first):
        sur = first.split()[0]
    else:
        sur = first.split()[-1] if first else "anon"
    return re.sub(r"[^a-z0-9]", "", _ascii(sur).lower()) + str(c["year"] or "nd") + f"_{c['id']}"


def _bib(c, ref_status: str = "") -> str:
    venue = c["venue"] or ""
    kind = "misc" if venue.lower() == "arxiv" else ("article" if re.search(r"journal|transactions|letters|electronics|access|magazine", venue, re.I) else "inproceedings")
    f = {"title": "{" + (c["title"] or "") + "}", "author": " and ".join(a.strip() for a in (c["authors"] or "").split(";") if a.strip()),
         "year": str(c["year"] or ""), "doi": c["doi"] or "", "eprint": c["arxiv_id"] or "",
         "note": f"reference {ref_status} (Scopus/Semantic Scholar)" if ref_status else ""}
    if kind == "article":
        f["journal"] = venue
    elif kind == "inproceedings":
        f["booktitle"] = venue
    else:
        f["howpublished"] = "arXiv"
    body = ",\n".join(f"  {k} = {{{v.replace('&', chr(92) + '&').replace('%', chr(92) + '%')}}}" for k, v in f.items() if v)
    return f"@{kind}{{{bibkey(c)},\n{body}\n}}\n"


def _write_csv(path: Path, rows, cols: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])


def export(con, root: Path) -> list[Path]:
    out = root / "outputs"
    out.mkdir(exist_ok=True)
    made: list[Path] = []
    refst = status_map(con)
    cands = con.execute("SELECT c.*, p.status AS pdf_status, p.path AS pdf_path, p.source AS pdf_source FROM candidates c "
                        "LEFT JOIN pdfs p ON p.candidate_id=c.id ORDER BY c.id").fetchall()
    rows = [dict(c) | {"ref_status": refst.get(c["id"], "not verified")} for c in cands]
    _write_csv(out / "candidates.csv", rows, ["id", "status", "ref_status", "reason", "doi", "arxiv_id", "eid", "title", "authors", "year", "venue",
                                              "source", "pdf_status", "pdf_source", "pdf_path"])
    rc = con.execute("SELECT r.*, c.title FROM refcheck r JOIN candidates c ON c.id=r.candidate_id ORDER BY r.candidate_id, r.source").fetchall()
    _write_csv(out / "refcheck.csv", rc, ["candidate_id", "title", "source", "found", "title_match", "year_ok", "doi_ok", "title_found",
                                          "year_found", "venue_found", "doi_found", "citations", "note"])
    made.append(out / "refcheck.csv")
    made.append(out / "candidates.csv")
    ev = con.execute("SELECT e.id, e.candidate_id, c.title, c.doi, e.field, e.value, e.quote, e.page, e.verified, e.reviewed, e.note "
                     "FROM evidence e JOIN candidates c ON c.id=e.candidate_id ORDER BY e.candidate_id, e.id").fetchall()
    _write_csv(out / "evidence.csv", ev, ["id", "candidate_id", "title", "doi", "field", "value", "quote", "page", "verified", "reviewed", "note"])
    made.append(out / "evidence.csv")
    sl = con.execute("SELECT * FROM search_log ORDER BY id").fetchall()
    _write_csv(out / "search_log.csv", sl, ["id", "ts", "source", "query", "params", "n_results", "cache_path"])
    made.append(out / "search_log.csv")
    inc = [c for c in cands if c["status"] in ("include", "maybe")]
    (out / "references.bib").write_text("\n".join(_bib(c, refst.get(c["id"], "")) for c in inc))
    made.append(out / "references.bib")

    cur = advisor.latest(con)
    L = ["# Review report", ""]
    if cur:
        L += [advisor.render_plan(cur[1]), f"_Plan #{cur[0]}: {'approved' if cur[2] else 'draft'}_", ""]
    counts = {r[0]: r[1] for r in con.execute("SELECT status, count(*) FROM candidates GROUP BY status")}
    npdf = con.execute("SELECT count(*) FROM pdfs WHERE status='ok'").fetchone()[0]
    L += ["## Summary", f"- Candidates by status: {counts}", f"- PDFs obtained: {npdf}",
          f"- Evidence: {len(ev)} (verified and reviewed: {sum(1 for e in ev if e['verified'] and e['reviewed'])}, "
          f"discarded/null: {sum(1 for e in ev if not e['verified'])})", ""]
    if (root / "outputs" / "review.md").exists():
        L += ["## Review", "Full text in [review.md](review.md); cited bibliography in [review.bib](review.bib).", ""]
    if rc:
        L += ["## Reference verification", "| Article | Source | Found | Title | Year | DOI | Citations | Note |", "|---|---|---|---|---|---|---|---|"]
        for r in rc:
            L.append(f"| [{bibkey(next(c for c in cands if c['id'] == r['candidate_id']))}] | {r['source']} | "
                     f"{'yes' if r['found'] else ('error' if r['found'] is None else 'no')} | "
                     f"{'' if r['title_match'] is None else r['title_match']} | {'' if r['year_ok'] is None else ('ok' if r['year_ok'] else 'diverge')} | "
                     f"{'' if r['doi_ok'] is None else ('ok' if r['doi_ok'] else 'diverge')} | {r['citations'] if r['citations'] is not None else ''} | "
                     f"{(r['note'] or '').replace('|', '/')[:120]} |")
        L.append("")
    L += ["## Evidence per article",
          "_Values only appear if the quote literally exists in the PDF and the Reviewer confirmed it. Discarded items are at the end of each article._", ""]
    by: dict[int, list] = {}
    for e in ev:
        by.setdefault(e["candidate_id"], []).append(e)
    for c in cands:
        if c["id"] not in by:
            continue
        L += [f"### [{bibkey(c)}] {c['title']} ({c['year']}) — reference: {refst.get(c['id'], 'not verified')}", f"{c['venue']} — {('doi:' + c['doi']) if c['doi'] else ('arXiv:' + str(c['arxiv_id']))}", "",
              "| Field | Value | Literal quote | Page |", "|---|---|---|---|"]
        for e in by[c["id"]]:
            if e["verified"] and e["reviewed"]:
                L.append(f"| {e['field']} | {e['value']} | “{(e['quote'] or '').replace('|', '/')}” | {e['page'] or '—'} |")
        bad = [e for e in by[c["id"]] if not (e["verified"] and e["reviewed"])]
        if bad:
            L += ["", "Descartados/nulos: " + "; ".join(f"{e['field']} ({e['note'] or 'not reviewed'})"[:160] for e in bad)]
        L.append("")
    (out / "report.md").write_text("\n".join(L))
    made.append(out / "report.md")
    made.append(report_html.write(out / "report.md"))
    return made
