"""Busca completa nas bases (consultas enviadas exatamente como aprovadas) e resumos dos candidatos."""
import os
import re

import httpx

from .. import obs, record
from ..tools.search import arxiv, openalex, scopus, semanticscholar
from ..tools.search.common import add_candidates, cache_get, cache_put, http, norm_doi, norm_title, throttle
from .protocol import Protocol, Query, arxiv_ref
from .recovery import classify

OPENALEX = "https://api.openalex.org/works"
ARXIV = "https://export.arxiv.org/api/query"
UA = {"User-Agent": "lit-review/0.1"}


class TooMany(RuntimeError):
    def __init__(self, total: int):
        super().__init__(f"{total} resultados, acima do limite do protocolo")
        self.total = total


# ---------------------------------------------------------------- uma página por base: (itens, total, próxima posição)

def _scopus(query: str, pos):
    r = scopus.request({"query": query, "view": "COMPLETE", "count": 25, "cursor": pos or "*"})
    if r.status_code in (401, 403):
        raise RuntimeError("Scopus: sem acesso à visão COMPLETE (resumos); confira a chave e o proxy institucional")
    r.raise_for_status()
    res = r.json()["search-results"]
    entries = [e for e in res.get("entry", []) if "error" not in e]
    nxt = (res.get("cursor") or {}).get("@next")
    return [scopus.item(e) for e in entries], int(res.get("opensearch:totalResults", 0)), nxt if entries else None


def _openalex_get(params: dict) -> dict:
    for name, var in (("mailto", "OPENALEX_EMAIL"), ("api_key", "OPENALEX_API_KEY")):
        if os.environ.get(var):
            params = params | {name: os.environ[var]}
    throttle("openalex", 0.2)
    r = http("openalex", "GET", OPENALEX, params=params, timeout=60, headers=UA)
    if r.status_code == 429:
        raise RuntimeError("OpenAlex: cota diária esgotada (429); defina OPENALEX_API_KEY ou rode de novo amanhã")
    r.raise_for_status()
    return r.json()


def _openalex(query: str, pos):
    d = _openalex_get({"filter": f"title_and_abstract.search:{query}", "per-page": 200, "cursor": pos or "*"})
    results = d.get("results", [])
    return [openalex.item(w) for w in results], int(d["meta"]["count"]), d["meta"].get("next_cursor") if results else None


def _arxiv(query: str, pos):
    start = pos or 0
    for attempt in range(4):  # a API às vezes devolve uma página vazia no meio dos resultados
        throttle("arxiv", 3.0 * (attempt + 1))
        r = http("arxiv", "GET", ARXIV, params={"search_query": query, "start": start, "max_results": 200, "sortBy": "submittedDate"},
                 timeout=90, headers=UA)
        r.raise_for_status()
        m = re.search(r"totalResults[^>]*>(\d+)<", r.text)
        if not m:
            raise RuntimeError("arXiv: resposta sem totalResults")
        total, items = int(m.group(1)), arxiv.parse(r.text)
        if items or start >= total:
            break
    nxt = start + len(items)
    return items, total, nxt if items and nxt < total else None


PAGES = {"scopus": _scopus, "openalex": _openalex, "arxiv": _arxiv}


def count(q: Query) -> int:
    """Total de resultados da consulta (uma chamada)."""
    return PAGES[q.source](q.query, None)[1]


def retrieve(q: Query, cache_dir, limit: int, ttl_days: float = 7, pilot: int = 0) -> tuple[list[dict], int]:
    """Todos os resultados; `TooMany` em vez de cortar em silêncio. No piloto, só os primeiros `pilot` (declarado no relatório)."""
    key = {"full": q.query} | ({"pilot": pilot} if pilot else {})
    hit = cache_get(cache_dir, f"{q.source}-full", key, ttl_days)
    if hit is not None:
        record.add_responses(hit.get("responses") or [])
        return hit["items"], hit["total"]
    items, pos, total = [], None, None
    with record.collect_responses() as got:
        while True:
            page, total, pos = PAGES[q.source](q.query, pos)
            if total > limit and not pilot:
                raise TooMany(total)
            items += page
            if pos is None or len(items) >= (min(total, pilot) if pilot else total):
                break
    if pilot:
        items = items[:pilot]
    if len(items) >= (min(total, pilot) if pilot else total):
        cache_put(cache_dir, f"{q.source}-full", key, {"items": items, "total": total, "responses": got})
    return items, total


def run_queries(con, cache_dir, study: str, p: Protocol, say=print, failures: list | None = None) -> dict:
    """`failures` (se dado) recebe um registro por consulta que não terminou: fonte, consulta, tipo, total e mensagem."""
    failures = [] if failures is None else failures
    done = failed = 0
    for q in p.queries:
        if con.execute("SELECT 1 FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 AND pilot=?",
                       (study, q.source, q.query, p.pilot)).fetchone():
            done += 1
            continue
        try:
            with record.collect_responses() as got:
                items, total = retrieve(q, cache_dir, p.max_per_query, pilot=p.pilot)
        except TooMany as e:
            failed += 1
            say(f"  {q.source}: {e.total} resultados > {p.max_per_query}; refine a consulta ou aumente max_per_query: {q.query}")
            failures.append({"source": q.source, "query": q.query, "kind": "too_many", "total": e.total, "message": str(e)})
            continue
        except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as e:
            failed += 1
            obs.error("study.search", e, source=q.source, query=q.query)
            say(f"  {q.source}: ERRO {type(e).__name__}: {str(e)[:200]}")
            failures.append({"source": q.source, "query": q.query, "kind": classify(e), "message": f"{type(e).__name__}: {e}"[:600]})
            continue
        ids: list[int] = []
        new, _ = add_candidates(con, items, ids)
        complete = len(items) >= (min(total, p.pilot) if p.pilot else total)
        run = con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot,responses) VALUES(?,?,?,?,?,?,?,?)",
                          (study, q.source, q.query, total, len(items), int(complete), p.pilot, record.dumped(got))).lastrowid
        con.executemany("INSERT OR IGNORE INTO hits(run_id,candidate_id) VALUES(?,?)", [(run, i) for i in ids])
        con.commit()
        done += complete
        failed += not complete
        say(f"  {q.source}: {len(items)}/{total} resultados, {new} novos{'' if complete else ' (INCOMPLETA: rode de novo)'}")
        if not complete:
            failures.append({"source": q.source, "query": q.query, "kind": "incomplete", "total": total,
                             "message": f"{len(items)} de {total}"})
    return {"consultas_completas": done, "com_problema": failed}


def runs(con, study: str, p: Protocol) -> list:
    """Última execução completa de cada consulta do protocolo atual."""
    out = []
    for q in p.queries:
        r = con.execute("SELECT * FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 AND pilot=? "
                        "ORDER BY id DESC LIMIT 1", (study, q.source, q.query, p.pilot)).fetchone()
        if r:
            out.append(r)
    return out


def records(con, study: str, p: Protocol) -> list:
    """Candidatos únicos do estudo: consultas do protocolo atual e snowballing. `batch` = iteração em que surgiu (0 = bases)."""
    batch: dict[int, int] = {}
    ids = [r["id"] for r in runs(con, study, p)]
    if ids:
        marks = ",".join("?" * len(ids))
        batch = {r[0]: 0 for r in con.execute(f"SELECT candidate_id FROM hits WHERE run_id IN ({marks})", ids)}
    # snowballing: tudo; nos outros métodos: só os artigos citados pelo usuário (conjunto inicial)
    only = "" if "snowballing" in p.methods else " AND s.direction='start'"
    for r in con.execute("SELECT l.candidate_id, min(s.iteration) FROM snow_links l JOIN snow_runs s ON s.id=l.run_id "
                         f"WHERE s.study=?{only} GROUP BY l.candidate_id", (study,)):
        batch.setdefault(r[0], r[1])
    return [dict(c) | {"batch": batch[c["id"]]} for c in con.execute("SELECT * FROM candidates ORDER BY id") if c["id"] in batch]


def known_found(con, study: str, p: Protocol) -> list[tuple[str, bool]]:
    ids = [r["id"] for r in runs(con, study, p)]
    found = {r[0] for r in con.execute(f"SELECT candidate_id FROM hits WHERE run_id IN ({','.join('?' * len(ids))})", ids)} if ids else set()
    rows = [r for r in records(con, study, p) if r["id"] in found] if ids else []
    dois = {norm_doi(r["doi"]) for r in rows if r["doi"]}
    titles = {norm_title(r["title"]) for r in rows}
    arxiv = {(r["arxiv_id"] or "").split("v")[0] for r in rows}
    # "achado pela busca" conta só o que veio das consultas (rodada 0 das bases), não o que o próprio usuário informou
    return [(k, arxiv_ref(k) in arxiv if arxiv_ref(k) else norm_doi(k) in dois or norm_title(k) in titles) for k in p.known_papers]


# ---------------------------------------------------------------- resumos

def _by_scopus(dois: list[str]) -> dict[str, str]:
    r = scopus.request({"query": " OR ".join(f'DOI("{d}")' for d in dois), "view": "COMPLETE", "count": 25})
    r.raise_for_status()
    return {norm_doi(e.get("prism:doi")): e.get("dc:description") or ""
            for e in r.json()["search-results"].get("entry", []) if "error" not in e}


def _by_s2(dois: list[str]) -> dict[str, str]:
    r = semanticscholar._request("POST", "/paper/batch", params={"fields": "abstract"}, json={"ids": [f"DOI:{d}" for d in dois]})
    r.raise_for_status()
    return {d: (paper or {}).get("abstract") or "" for d, paper in zip(dois, r.json())}


def _by_openalex(dois: list[str]) -> dict[str, str]:
    d = _openalex_get({"filter": "doi:" + "|".join(dois), "per-page": 50})
    return {norm_doi(w.get("doi")): openalex._abstract(w.get("abstract_inverted_index")) for w in d.get("results", [])}


ABSTRACT_SOURCES = (("scopus", _by_scopus, 25), ("semanticscholar", _by_s2, 500), ("openalex", _by_openalex, 50))


def fill_abstracts(con, rows: list, say=print) -> dict:
    """Completa por DOI os resumos que faltam, fonte por fonte; o que sobrar fica vazio (e é informado)."""
    missing = {norm_doi(r["doi"]): r["id"] for r in rows
               if not (r["abstract"] or "").strip() and r["doi"] and not re.search(r'["|,()\s]', r["doi"])}
    got: dict[str, int] = {}
    for name, fn, size in ABSTRACT_SOURCES:
        dois = list(missing)
        for i in range(0, len(dois), size):
            part = dois[i:i + size]
            try:
                found = fn(part)
            except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as e:
                obs.error("study.abstracts", e, source=name, n=len(part))
                say(f"  resumos ({name}): ERRO {type(e).__name__}: {str(e)[:160]}")
                break
            for doi, text in found.items():
                if text and doi in missing:
                    con.execute("UPDATE candidates SET abstract=? WHERE id=?", (text, missing.pop(doi)))
                    got[name] = got.get(name, 0) + 1
            con.commit()
        say(f"  resumos via {name}: {got.get(name, 0)}; ainda sem: {len(missing)}")
    ids = [r["id"] for r in rows]
    left = sum(not (con.execute("SELECT abstract FROM candidates WHERE id=?", (i,)).fetchone()[0] or "").strip() for i in ids)
    return {"obtidos": got, "sem_resumo": left, "total": len(ids)}
