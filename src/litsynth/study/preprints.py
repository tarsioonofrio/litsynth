"""Preprints do arXiv: o arXiv só serve para obter o artigo; venue, ano e DOI vêm de onde ele foi publicado.

Consulta o OpenAlex em lote pelo DOI do arXiv. Só troca os metadados quando o OpenAlex diz que há uma versão em revista ou
congresso com o mesmo título; o que estava antes fica em `preprints`, e o ID do arXiv continua no registro para achar o PDF.
Quando nada é achado, o registro segue como preprint, e isso é dito.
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
    """O ID do arXiv sem endereço nem versão: 2401.03462v2 e https://arxiv.org/abs/2401.03462 viram 2401.03462."""
    v = re.sub(r"^(https?://)?(www\.)?arxiv\.org/(abs|pdf)/|^arxiv:", "", (value or "").strip().lower())
    return re.sub(r"v\d+$", "", re.sub(r"\.pdf$", "", v))


def venue_of(work: dict) -> dict | None:
    """O local de publicação do trabalho que não é o arXiv: {venue, year, doi, type}."""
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
    """Registros do arXiv que ainda se apresentam como preprint e não foram consultados há pouco."""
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
    """Troca venue, ano e DOI dos preprints que têm versão publicada. Devolve as contagens por situação."""
    todo = pending(con, ids, force)
    counts = {"consultados": len(todo), "publicados": 0, "só preprint": 0, "título diferente": 0, "duplicados": 0, "falhou": 0}
    if todo:
        say(f"  procurando a versão publicada de {len(todo)} preprints do arXiv (OpenAlex)...")
    for i in range(0, len(todo), BATCH):
        part = todo[i:i + BATCH]
        wanted = {key(r["arxiv_id"]): r for r in part}
        try:
            throttle("openalex", 0.2)
            data = openalex.get({"filter": "doi:" + "|".join(f"10.48550/arxiv.{k}" for k in wanted), "select": SELECT, "per-page": 100},
                                timeout=60)
        except ERRORS as e:  # o que veio fica; o resto é pedido de novo na próxima vez
            obs.error("study.preprints", e, at=i, of=len(todo))
            counts["falhou"] += len(todo) - i
            say(f"  OpenAlex falhou em {i} de {len(todo)} ({type(e).__name__}: {str(e)[:120]}); o resto fica para depois")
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
        return "nenhum preprint a consultar."
    text = (f"{counts['publicados']} de {counts['consultados']} têm versão publicada (venue, ano e DOI passam a ser os dela); "
            f"{counts['só preprint']} seguem como preprint")
    if counts["título diferente"]:
        text += f"; {counts['título diferente']} não conferiram o título e ficaram como estavam"
    if counts["duplicados"]:
        text += f"; {counts['duplicados']} já existem na base com o DOI publicado (veja `study resolve`)"
    if counts["falhou"]:
        text += f"; {counts['falhou']} não foram consultados por falha de rede"
    return text + "."


def effect(con, p) -> list[str]:
    """O que a troca mudou para o estudo: anos e a faixa de anos do protocolo. Só leitura."""
    rows = con.execute("SELECT c.id, c.title, c.venue, p.arxiv_year, p.year, p.duplicate_of FROM preprints p JOIN candidates c "
                       "ON c.id=p.candidate_id WHERE p.state='published'").fetchall()
    moved = [r for r in rows if r["arxiv_year"] != r["year"] and r["year"]]
    into = [r for r in moved if in_years(p, r["year"]) and not in_years(p, r["arxiv_year"])]
    out = [r for r in moved if in_years(p, r["arxiv_year"]) and not in_years(p, r["year"])]
    lines = [f"Preprints com versão publicada: {len(rows)}; mudaram de ano: {len(moved)} "
             f"(entram na faixa {p.year_from or '…'}–{p.year_to or '…'}: {len(into)}; saem dela: {len(out)})."]
    lines += [f"  entra: #{r['id']} {r['arxiv_year']} -> {r['year']} {r['venue'][:40]} | {r['title'][:60]}" for r in into[:8]]
    lines += [f"  sai: #{r['id']} {r['arxiv_year']} -> {r['year']} {r['venue'][:40]} | {r['title'][:60]}" for r in out[:8]]
    if merged := con.execute("SELECT count(*) FROM preprints WHERE state='merged'").fetchone()[0]:
        lines.append(f"{merged} registros foram fundidos ao do mesmo artigo (DOI igual) e saíram dos estudos.")
    if dup := [r for r in rows if r["duplicate_of"]]:
        lines.append(f"{len(dup)} já existem na base com o mesmo DOI publicado (registro duplicado do mesmo artigo; "
                     "`study resolve --merge` funde):")
        lines += [f"  #{r['id']} repete #{r['duplicate_of']}: {r['title'][:70]}" for r in dup[:8]]
    return lines


def _work_done(con, cid: int) -> int:
    """Quanto trabalho já está gravado neste registro: decisões, respostas, PDF e trechos."""
    return sum(con.execute(q, (cid,)).fetchone()[0] for q in (
        "SELECT count(*) FROM decisions WHERE candidate_id=?", "SELECT count(*) FROM answers WHERE candidate_id=?",
        "SELECT count(*) FROM pdfs WHERE candidate_id=? AND status='ok'", "SELECT count(*) FROM chunks WHERE candidate_id=?"))


def merge(con, say=print) -> list[tuple[int, int]]:
    """Funde os registros do mesmo artigo (preprint e versão publicada com o mesmo DOI). Fica o que tem mais trabalho gravado (empate:
    o que não é do arXiv); ele recebe os identificadores e as buscas do outro, que sai dos estudos mas não é apagado. [(fica, sai)]."""
    done = []
    for r in con.execute("SELECT candidate_id, duplicate_of FROM preprints WHERE state='published' AND duplicate_of IS NOT NULL").fetchall():
        a, b = r["candidate_id"], r["duplicate_of"]
        keep, drop = (a, b) if _work_done(con, a) > _work_done(con, b) else (b, a)
        ours, theirs = (dict(con.execute("SELECT * FROM candidates WHERE id=?", (x,)).fetchone()) for x in (keep, drop))
        con.execute("UPDATE candidates SET doi=NULL, arxiv_id=NULL, eid=NULL WHERE id=?", (drop,))  # os identificadores passam ao que fica
        published = con.execute("SELECT venue, year FROM preprints WHERE candidate_id=?", (a,)).fetchone()
        for col in ("doi", "arxiv_id", "eid", "authors", "abstract"):
            if theirs[col] and not (ours[col] or "").strip():
                con.execute(f"UPDATE candidates SET {col}=? WHERE id=?", (theirs[col], keep))
        if keep == a and not ours["doi"]:
            con.execute("UPDATE candidates SET doi=(SELECT doi FROM preprints WHERE candidate_id=?) WHERE id=?", (a, keep))
        if keep == a and published and published["venue"]:  # o registro da publicação já traz o próprio venue
            con.execute("UPDATE candidates SET venue=?, year=COALESCE(?, year) WHERE id=?", (published["venue"], published["year"], keep))
        con.execute("INSERT OR IGNORE INTO hits(run_id,candidate_id) SELECT run_id, ? FROM hits WHERE candidate_id=?", (keep, drop))
        con.execute("DELETE FROM hits WHERE candidate_id=?", (drop,))
        con.execute("INSERT OR IGNORE INTO snow_links(run_id,candidate_id) SELECT run_id, ? FROM snow_links WHERE candidate_id=?", (keep, drop))
        con.execute("DELETE FROM snow_links WHERE candidate_id=?", (drop,))
        con.execute("INSERT OR REPLACE INTO preprints(candidate_id,state,duplicate_of,checked) VALUES(?,?,?,?)",
                    (drop, "merged", keep, time.time()))
        if keep == a:  # o que fica já não é "duplicado de" ninguém
            con.execute("UPDATE preprints SET duplicate_of=NULL WHERE candidate_id=?", (keep,))
        done.append((keep, drop))
    con.commit()
    if done:
        say(f"  {len(done)} registros do mesmo artigo fundidos (o que sai deixa os estudos; nada foi apagado).")
    return done
