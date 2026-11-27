"""Verificação das referências em fontes independentes (Scopus e Semantic Scholar).

Para cada artigo: existe na fonte? título confere (similaridade)? ano confere (±1: preprint x versão publicada)? DOI confere?
Status final: verified (achado em ≥1 fonte com título e ano coerentes), mismatch (achado, mas diverge) ou unverified (não achado).
Só completa campos vazios (DOI/venue/ano) quando o título confere fortemente; nunca sobrescreve.
"""
import os
from difflib import SequenceMatcher

from . import obs
from .tools.search import scopus, semanticscholar
from .tools.search.common import norm_doi, norm_title

SOURCES = {"scopus": scopus.lookup, "semanticscholar": semanticscholar.lookup}
PREFETCH = {"semanticscholar": semanticscholar.prefetch}  # consulta em lote, antes do laço
CACHED = {"semanticscholar": semanticscholar.cached}  # o que dá para responder mesmo com a fonte desligada
TITLE_OK = 0.88
MAX_FAILURES = 3  # depois disso a fonte é desligada até a próxima execução


def _compare(c, r: dict) -> dict:
    if not r.get("found"):
        return {"found": 0, "title_match": 0.0, "year_ok": None, "doi_ok": None, "note": "não encontrado"}
    sim = SequenceMatcher(None, norm_title(c["title"]), norm_title(r["title"])).ratio()
    year_ok = None if not (c["year"] and r["year"]) else int(abs(int(c["year"]) - int(r["year"])) <= 1)
    doi_ok = None if not (c["doi"] and r["doi"]) else int(norm_doi(c["doi"]) == norm_doi(r["doi"]))
    notes = []
    if doi_ok == 0 and norm_doi(r["doi"]).startswith("10.48550/arxiv"):
        doi_ok = None  # a fonte unifica preprint e versão publicada; DOI do arXiv não é conflito
        notes.append("fonte devolveu o DOI do preprint arXiv (mesmo trabalho)")
    if sim < TITLE_OK:
        notes.append(f"título diverge ({sim:.2f}): {r['title'][:80]}")
    if year_ok == 0:
        notes.append(f"ano diverge ({c['year']} x {r['year']})")
    if doi_ok == 0:
        notes.append(f"DOI diverge ({c['doi']} x {r['doi']})")
    return {"found": 1, "title_match": round(sim, 3), "year_ok": year_ok, "doi_ok": doi_ok, "note": "; ".join(notes)}


def overall(rows: list) -> str:
    good = [r for r in rows if r["found"] and r["title_match"] >= TITLE_OK and r["year_ok"] != 0]
    if good:
        return "verified"
    return "mismatch" if any(r["found"] for r in rows) else "unverified"


def verify_candidates(con, cache_dir, statuses=("include", "maybe"), sources=None, say=print) -> dict:
    sources = sources or [s for s in SOURCES if s != "scopus" or os.environ.get("ELSEVIER_API_KEY")]
    ph = ",".join("?" * len(statuses))
    cands = con.execute(f"SELECT * FROM candidates WHERE status IN ({ph}) ORDER BY id", list(statuses)).fetchall()
    counts = {"verified": 0, "mismatch": 0, "unverified": 0}
    failures = {s: 0 for s in sources}  # falhas seguidas por fonte
    for s in sources:
        if s in PREFETCH:
            try:
                n = PREFETCH[s](cands, cache_dir)
                if n:
                    say(f"  {s}: {n} identificadores resolvidos em lote")
            except Exception as e:  # noqa: BLE001  (sem o lote, segue um a um)
                obs.error("verify.prefetch", e, source=s, candidates=len(cands))
                say(f"  {s}: consulta em lote falhou ({str(e)[:120]}); sigo um a um")
    for c in cands:
        rows = []
        for s in sources:
            if failures[s] >= MAX_FAILURES and not (s in CACHED and CACHED[s](c, cache_dir)):
                continue
            try:
                r = SOURCES[s](c, cache_dir)
                failures[s] = 0
            except Exception as e:  # noqa: BLE001
                con.execute("INSERT OR REPLACE INTO refcheck(candidate_id,source,found,note) VALUES(?,?,NULL,?)",
                            (c["id"], s, f"erro: {type(e).__name__}: {str(e)[:150]}"))
                obs.error("verify.lookup", e, source=s, candidate_id=c["id"])
                say(f"  #{c['id']} {s}: erro: {str(e)[:150]}")
                failures[s] += 1
                if failures[s] == MAX_FAILURES:
                    obs.error("verify.source_off", e, source=s)
                    say(f"  {s}: {MAX_FAILURES} falhas seguidas; deixo de consultar nesta execução ({str(e)[:120]})")
                continue
            cmp = _compare(c, r)
            rows.append(cmp)
            con.execute("INSERT OR REPLACE INTO refcheck(candidate_id,source,found,title_match,year_ok,doi_ok,title_found,year_found,"
                        "venue_found,doi_found,citations,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (c["id"], s, cmp["found"], cmp["title_match"], cmp["year_ok"], cmp["doi_ok"], r.get("title"), r.get("year"),
                         r.get("venue"), r.get("doi"), r.get("citations"), cmp["note"]))
            if cmp["found"] and cmp["title_match"] >= 0.95:  # completa lacunas, nunca sobrescreve
                for col, val in (("doi", norm_doi(r.get("doi"))), ("venue", r.get("venue")), ("year", r.get("year"))):
                    if val:
                        con.execute(f"UPDATE candidates SET {col}=? WHERE id=? AND ({col} IS NULL OR {col}='')", (val, c["id"]))
        con.commit()
        st = overall(rows) if rows else "unverified"
        obs.event("verify", candidate_id=c["id"], status=st, rows=rows)
        counts[st] += 1
        say(f"  #{c['id']} {st:10} {c['title'][:60]}")
    return counts


def status_map(con) -> dict[int, str]:
    """Status final por candidato a partir de refcheck (para export)."""
    by: dict[int, list] = {}
    for r in con.execute("SELECT candidate_id, found, title_match, year_ok FROM refcheck WHERE found IS NOT NULL"):
        by.setdefault(r["candidate_id"], []).append(r)
    return {k: overall(v) for k, v in by.items()}
