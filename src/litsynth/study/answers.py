"""Answers per article and item (classification, quality, extraction): source text, checked quote and human sample."""
import csv
import json
import random
from pathlib import Path

from .. import fulltext, record
from ..agents.extract import _norm, locate_quote
from ..agents.survey import body_text
from ..index import pdf_pages
from .protocol import Protocol, folder
from .screen import pick, read_csv

_YES = {"yes": 1, "y": 1, "sim": 1, "s": 1, "1": 1, "no": 0, "n": 0, "nao": 0, "não": 0, "0": 0}


def pdf_path(con, cid: int) -> str | None:
    r = con.execute("SELECT path FROM pdfs WHERE candidate_id=? AND status='ok'", (cid,)).fetchone()
    return r[0] if r else None


def source(con, paper: dict, limit: int = 150_000, abstract_only: bool = False, pick=None) -> tuple[str, list[str], str | None]:
    """(text for the model, PDF pages, HTML). Without a PDF (or with `abstract_only`), title and abstract only. `pick(id)` returns the
    chosen excerpts of the text (None: uses the whole text); the pages stay complete, to check the quotes."""
    head = f"TITLE: {paper['title']} ({paper['year']}; {paper.get('venue') or 'venue unknown'})\nABSTRACT: {paper.get('abstract') or '(none)'}"
    path = None if abstract_only else pdf_path(con, paper["id"])
    if not path:
        return head, [], None
    pages, html = pdf_pages(path), fulltext.text(path)
    text = html or body_text(pages)
    record.extracted(paper["id"], text, "html" if html else "pdf")
    if pick and (chosen := pick(paper["id"])):
        return f"{head}\n\nEXCERPTS FROM THE FULL TEXT:\n{chosen}", pages, html
    if len(text) > limit:  # beginning and end: introduction, method and conclusion
        text = text[:limit * 3 // 4] + "\n[...]\n" + text[-limit // 4:]
    return f"{head}\n\nFULL TEXT:\n{text}", pages, html


def verify(quote: str, paper: dict, pages: list[str], html: str | None) -> tuple[bool, int | None]:
    """Is the quote literally in the abstract, in the PDF or in the HTML?"""
    if pages or html:
        found, page = locate_quote(quote, pages, html, None)
        if found:
            return True, page
    q = _norm(quote or "")
    return len(q) >= 15 and q in _norm(f"{paper['title']}. {paper.get('abstract') or ''}"), None


def save(con, study: str, kind: str, version: str, cid: int, role: str, model: str, rows: list[dict]) -> None:
    """Replaces the answers of this article and assessor. rows: {item, value, quote, page, verified, note}."""
    con.execute("DELETE FROM answers WHERE study=? AND kind=? AND version=? AND candidate_id=? AND role=?",
                (study, kind, version, cid, role))
    con.executemany(
        "INSERT OR REPLACE INTO answers(study,kind,version,candidate_id,item,role,value,quote,page,verified,note,model,calls) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(study, kind, version, cid, r["item"], role, r["value"], r.get("quote"), r.get("page"), int(bool(r.get("verified"))),
          r.get("note", ""), model, r.get("calls") or record.attached()) for r in rows])  # a copied row keeps its origin
    con.commit()


def load(con, study: str, kind: str, version: str, role: str = "final") -> dict[int, dict[str, dict]]:
    out: dict[int, dict[str, dict]] = {}
    for r in con.execute("SELECT * FROM answers WHERE study=? AND kind=? AND version=? AND role=? ORDER BY candidate_id, item",
                         (study, kind, version, role)):
        out.setdefault(r["candidate_id"], {})[r["item"]] = dict(r)
    return out


# ---------------------------------------------------------------- sample checked by the user

def _file(root: Path, study: str, kind: str) -> Path:
    return folder(root, study) / f"sample_{kind}.csv"


def _universe(con, study: str, kind: str, version: str) -> set[int]:
    """Articles that were already answered when the sample was drawn."""
    r = con.execute("SELECT value FROM meta WHERE key=?", (f"universe:{study}:{kind}:{version}",)).fetchone()
    return set(json.loads(r[0])) if r else set()


def draw(con, root: Path, study: str, kind: str, version: str, p: Protocol, labels: dict[str, str]) -> Path:
    """Draws answers (article, item) and writes the CSV for the user to mark whether each is right.

    Articles answered after a draw (e.g. coming from snowballing) get their own sample; what was already marked stays.
    """
    data = load(con, study, kind, version)
    if not data:
        raise SystemExit(f"litsynth: nothing to check in '{kind}' for the current scheme.")
    path = _file(root, study, kind)
    fresh = set(data) - _universe(con, study, kind, version)
    if fresh:
        strata: dict[str, list] = {}
        for c in sorted(fresh):
            for i, a in sorted(data[c].items()):
                strata.setdefault("verified" if a["verified"] else "unverified", []).append((c, i))
        con.executemany("INSERT OR REPLACE INTO checks(study,kind,version,candidate_id,item) VALUES(?,?,?,?,?)",
                        [(study, kind, version, c, i) for (c, i), _ in pick(strata, p, p.seed)])
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                    (f"universe:{study}:{kind}:{version}", json.dumps(sorted(set(data)))))
        con.commit()
        path.unlink(missing_ok=True)
    if path.exists():
        return path
    chosen = [(r[0], r[1]) for r in con.execute(
        "SELECT candidate_id,item FROM checks WHERE study=? AND kind=? AND version=? AND human IS NULL "
        "ORDER BY candidate_id,item", (study, kind, version)) if r[1] in data.get(r[0], {})]
    papers = {r["id"]: r for r in con.execute("SELECT id,title,doi FROM candidates")}
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "item", "correct (yes/no)", "question", "answer", "quote", "title", "doi", "pdf"])
        for c, i in random.Random(p.seed).sample(chosen, len(chosen)):
            a = data[c][i]
            w.writerow([c, i, "", labels.get(i.split(":")[0], i), a["value"], a["quote"], papers[c]["title"], papers[c]["doi"],
                        pdf_path(con, c) or ""])
    return path


def check(con, root: Path, study: str, kind: str, version: str, p: Protocol, path: Path | None = None) -> dict:
    pending = {(r[0], r[1]) for r in con.execute(
        "SELECT candidate_id,item FROM checks WHERE study=? AND kind=? AND version=? AND human IS NULL", (study, kind, version))}
    path = path or _file(root, study, kind)
    if pending:
        try:
            got = {(int(r[0]), r[1]): _YES.get(r[2].strip().lower()) for r in read_csv(path)}
        except (ValueError, IndexError) as e:
            raise SystemExit(f"litsynth: {path} is malformed: {type(e).__name__}: {e}") from e
        blank = sorted(k for k in pending if got.get(k) is None)
        if blank:
            raise SystemExit(f"litsynth: missing answers (yes/no) for {blank[:10]}")
        for c, i in pending:
            con.execute("UPDATE checks SET human=? WHERE study=? AND kind=? AND version=? AND candidate_id=? AND item=?",
                        (got[(c, i)], study, kind, version, c, i))
        con.commit()
    r = result(con, study, kind, version, p)
    if not r:
        raise SystemExit(f"litsynth: there is no current sample for all the articles; run study sample {kind}.")
    return r


def result(con, study: str, kind: str, version: str, p: Protocol) -> dict | None:
    """None if there is no sample, if something is left unmarked or if there are articles answered after the last draw."""
    rows = con.execute("SELECT candidate_id,item,human FROM checks WHERE study=? AND kind=? AND version=?",
                       (study, kind, version)).fetchall()
    if not rows or any(r["human"] is None for r in rows):
        return None
    if set(load(con, study, kind, version)) - _universe(con, study, kind, version):
        return None
    wrong = [(r["candidate_id"], r["item"]) for r in rows if not r["human"]]
    error = len(wrong) / len(rows)
    return {"n": len(rows), "errors": len(wrong), "error": error, "passed": error <= p.max_error, "wrong": wrong}


# ---------------------------------------------------------------- reports up to date

def _signature(ids: list[int], version: str) -> str:
    return json.dumps([version, sorted(ids)])


def mark_report(con, study: str, kind: str, ids: list[int], version: str) -> None:
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (f"report:{study}:{kind}", _signature(ids, version)))
    con.commit()


def report_current(con, study: str, kind: str, ids: list[int], version: str) -> bool:
    """False if the report does not exist or was made with another protocol, scheme or set of articles."""
    r = con.execute("SELECT value FROM meta WHERE key=?", (f"report:{study}:{kind}",)).fetchone()
    return bool(r) and r[0] == _signature(ids, version)


def describe(r: dict | None, p: Protocol) -> str:
    if not r:
        return "Human verification sample: not completed."
    return (f"Human verification sample: {r['errors']} wrong in {r['n']} answers ({r['error']:.1%}; limit {p.max_error:.0%}, "
            f"{'passed' if r['passed'] else 'FAILED'}).")
