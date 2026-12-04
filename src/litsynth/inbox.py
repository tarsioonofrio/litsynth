"""Imports PDFs dropped into inbox/ (downloaded by hand): identifies the article, validates and moves it to pdfs/."""
import hashlib
import re
import shutil
from pathlib import Path

from .index import pdf_pages
from .tools.fetch.validate import validate_pdf
from .tools.search.common import norm_doi, norm_title

_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)


def match_candidate(con, pdf: Path) -> tuple[int | None, str]:
    """Returns (candidate_id, how) using the file name, the DOI in the text or the title on page 1."""
    stem = pdf.stem
    if stem.isdigit() and con.execute("SELECT 1 FROM candidates WHERE id=?", (int(stem),)).fetchone():
        return int(stem), "nome=id"
    doi_from_name = norm_doi(stem.replace("_", "/", 1)) if stem.startswith("10.") else None
    if doi_from_name:
        r = con.execute("SELECT id FROM candidates WHERE doi=?", (doi_from_name,)).fetchone()
        if r:
            return r["id"], "nome=doi"
    try:
        pages = pdf_pages(str(pdf))[:2]
    except Exception:  # noqa: BLE001
        return None, "unreadable"
    text = " ".join(pages)
    for d in dict.fromkeys(m.rstrip(".,;)") for m in _DOI.findall(text)):
        r = con.execute("SELECT id FROM candidates WHERE doi=?", (norm_doi(d),)).fetchone()
        if r:
            return r["id"], "doi in the text"
    for m in re.findall(r"arXiv:\s*(\d{4}\.\d{4,5})", text, re.I):
        r = con.execute("SELECT id FROM candidates WHERE arxiv_id=?", (m,)).fetchone()
        if r:
            return r["id"], "arXiv in the text"
    nt = norm_title(text[:3000])
    best = None
    for r in con.execute("SELECT id, title FROM candidates"):
        t = norm_title(r["title"])
        if len(t) >= 25 and t in nt and (best is None or len(t) > best[1]):
            best = (r["id"], len(t))
    return (best[0], "title on page 1") if best else (None, "no match")


def import_inbox(con, root: Path, say=print) -> dict:
    inbox, pdfs = root / "inbox", root / "pdfs"
    pdfs.mkdir(exist_ok=True)
    done, left = [], []
    for f in sorted(inbox.glob("*.pdf")) if inbox.exists() else []:
        ok, msg = validate_pdf(f)
        if not ok:
            say(f"  {f.name}: invalid ({msg}); kept in the inbox")
            left.append(f.name)
            continue
        cid, how = match_candidate(con, f)
        if cid is None:
            say(f"  {f.name}: could not identify the article ({how}); rename it to <id>.pdf or <doi with _>.pdf")
            left.append(f.name)
            continue
        row = con.execute("SELECT doi, arxiv_id FROM candidates WHERE id=?", (cid,)).fetchone()
        base = row["doi"] or (f"arxiv_{row['arxiv_id']}" if row["arxiv_id"] else f"cand_{cid}")
        name = re.sub(r"[^\w.-]+", "_", base) + ".pdf"
        dest = pdfs / name
        shutil.move(str(f), dest)
        sha = hashlib.sha256(dest.read_bytes()).hexdigest()
        con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,source,sha256,status,error) VALUES(?,?,?,?,?,NULL)",
                    (cid, str(dest), "inbox", sha, "ok"))
        con.commit()
        _drop_pending(root, cid)
        say(f"  {f.name} -> #{cid} ({how}), {msg}")
        done.append(cid)
    return {"importados": len(done), "pendentes_na_inbox": left}


def _drop_pending(root: Path, cid: int) -> None:
    p = root / "pending.txt"
    if p.exists():
        keep = [l for l in p.read_text().splitlines() if l.split("\t", 1)[0] != str(cid)]
        p.write_text("\n".join(keep) + ("\n" if keep else ""))
