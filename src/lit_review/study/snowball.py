"""Snowballing (Wohlin): conjunto inicial, referências (backward) e citações (forward) dos incluídos, até saturar.

Fontes: Semantic Scholar e OpenAlex. Cada consulta fica em `snow_runs` (quantos achou, completa ou não), para o relato.
"""
import json
import urllib.parse
from difflib import SequenceMatcher

import httpx

from .. import obs
from ..tools.search import openalex, semanticscholar
from ..tools.search.common import add_candidates, norm_doi, norm_title
from .protocol import Protocol, arxiv_ref
from .screen import decisions, eligible, included
from .search import _openalex_get, records

DIRECTIONS = ("backward", "forward")
FIELDS = "title,abstract,year,venue,authors,externalIds"
ERRORS = (httpx.HTTPError, RuntimeError, KeyError, ValueError)
UNAVAILABLE = "artigo ou lista indisponível"


class TooMany(RuntimeError):
    pass


def _same(a: str, b: str) -> bool:
    return SequenceMatcher(None, norm_title(a), norm_title(b)).ratio() >= 0.95


# ---------------------------------------------------------------- Semantic Scholar

def _s2_item(p: dict) -> dict:
    ids = p.get("externalIds") or {}
    return {"title": p.get("title") or "", "abstract": p.get("abstract") or "", "year": p.get("year"), "venue": p.get("venue") or "",
            "authors": "; ".join(a.get("name", "") for a in (p.get("authors") or [])[:12]), "doi": ids.get("DOI"),
            "arxiv_id": ids.get("ArXiv"), "source": "semanticscholar"}


def _s2_json(path: str, params: dict) -> dict | None:
    r = semanticscholar._request("GET", path, params=params)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


_found: dict[str, dict] = {}  # evita repetir a busca do mesmo artigo (limite de requisições apertado)


def _s2_find(c: dict) -> dict | None:
    key = c.get("doi") or c.get("arxiv_id") or c["title"]
    if key not in _found:
        got = _s2_lookup(c)
        if not got:
            return None
        _found[key] = got
    return _found[key]


def _s2_lookup(c: dict) -> dict | None:
    for ref in ([f"DOI:{urllib.parse.quote(c['doi'], safe='/')}"] if c.get("doi") else []) + (
            [f"ARXIV:{c['arxiv_id']}"] if c.get("arxiv_id") else []):
        d = _s2_json(f"/paper/{ref}", {"fields": FIELDS})
        if d:
            return d
    if not c["title"]:
        return None
    d = _s2_json("/paper/search/match", {"query": c["title"][:200], "fields": FIELDS})
    return next((x for x in (d or {}).get("data", []) if _same(c["title"], x.get("title") or "")), None)


def s2_neighbours(c: dict, direction: str, limit: int) -> list[dict] | None:
    """None se o artigo não existe na base ou ela não libera a lista (comum para referências de algumas editoras)."""
    found = _s2_find(c)
    if not found:
        return None
    path, key = ("references", "citedPaper") if direction == "backward" else ("citations", "citingPaper")
    out, offset = [], 0
    while offset is not None:
        d = _s2_json(f"/paper/{found['paperId']}/{path}", {"fields": FIELDS, "limit": 1000, "offset": offset})
        if d is None or d.get("data") is None:
            return None
        out += [_s2_item(x[key]) for x in d["data"] if (x.get(key) or {}).get("title")]
        offset = d.get("next")
        if len(out) > limit or (offset or 0) >= 9000:  # a API não pagina além disso: não cortar em silêncio
            raise TooMany(f"mais de {min(limit, 9000)} artigos")
    return out


# ---------------------------------------------------------------- OpenAlex

def _oa_find(c: dict) -> dict | None:
    dois = [c["doi"]] if c.get("doi") else []
    if c.get("arxiv_id"):
        dois.append(f"10.48550/arxiv.{c['arxiv_id'].split('v')[0]}")
    for doi in dois:
        res = _openalex_get({"filter": f"doi:{doi}", "per-page": 1}).get("results", [])
        if res:
            return res[0]
    words = " ".join(norm_title(c["title"]).split()[:20])
    if not words:
        return None
    res = _openalex_get({"filter": f"title.search:{words}", "per-page": 5}).get("results", [])
    return next((w for w in res if _same(c["title"], w.get("title") or "")), None)


def oa_neighbours(c: dict, direction: str, limit: int) -> list[dict] | None:
    work = _oa_find(c)
    if not work:
        return None
    if direction == "backward":
        ids = [w.rsplit("/", 1)[-1] for w in work.get("referenced_works") or []]
        if not ids:
            return None
        if len(ids) > limit:
            raise TooMany(f"{len(ids)} referências")
        out = []
        for i in range(0, len(ids), 50):
            d = _openalex_get({"filter": "openalex:" + "|".join(ids[i:i + 50]), "per-page": 50})
            out += [openalex.item(w) for w in d.get("results", [])]
        return out
    out, cursor, wid = [], "*", work["id"].rsplit("/", 1)[-1]
    while cursor:
        d = _openalex_get({"filter": f"cites:{wid}", "per-page": 200, "cursor": cursor})
        if d["meta"]["count"] > limit:
            raise TooMany(f"{d['meta']['count']} citações")
        out += [openalex.item(w) for w in d.get("results", [])]
        cursor = d["meta"].get("next_cursor") if d.get("results") else None
    return out


SOURCES = {"semanticscholar": s2_neighbours, "openalex": oa_neighbours}


# ---------------------------------------------------------------- conjunto inicial

def resolve(con, ref: str) -> int | None:
    """Candidato para um DOI ou título do conjunto inicial: o do banco, ou o registrado numa base."""
    aid = arxiv_ref(ref)
    doi, nt = norm_doi(ref), norm_title(ref)
    for r in con.execute("SELECT id, doi, arxiv_id, title FROM candidates"):
        if (aid and (r["arxiv_id"] or "").split("v")[0] == aid) or (r["doi"] and norm_doi(r["doi"]) == doi) \
                or norm_title(r["title"]) == nt:
            return r["id"]
    c = {"doi": doi if doi and doi.startswith("10.") and not aid else None, "arxiv_id": aid, "title": "" if aid else ref}
    for name, find, item in (("semanticscholar", _s2_find, _s2_item), ("openalex", _oa_find, openalex.item)):
        try:
            found = find(c)
        except ERRORS as e:
            obs.error("study.snowball.resolve", e, source=name, ref=ref)
            continue
        if found:
            ids: list[int] = []
            add_candidates(con, [item(found)], ids)
            return ids[0] if ids else None
    return None


def _record(con, study: str, iteration: int, parent, direction: str, source: str, items, complete: bool, note: str = "") -> int:
    ids: list[int] = []
    new, _ = add_candidates(con, items, ids) if items else (0, 0)
    run = con.execute("INSERT INTO snow_runs(study,iteration,parent_id,direction,source,found,complete,note) VALUES(?,?,?,?,?,?,?,?)",
                      (study, iteration, parent, direction, source, len(items), int(complete), note)).lastrowid
    con.executemany("INSERT OR IGNORE INTO snow_links(run_id,candidate_id) VALUES(?,?)", [(run, i) for i in ids if i != parent])
    con.commit()
    return new


def start_set(con, study: str, p: Protocol, say=print) -> int:
    """Registra como rodada 0 os known_papers do protocolo (também passam pela triagem). Devolve quantos faltam."""
    done = {r[0] for r in con.execute("SELECT note FROM snow_runs WHERE study=? AND direction='start' AND complete=1", (study,))}
    missing = 0
    for ref in p.known_papers:
        if ref in done:
            continue
        cid = resolve(con, ref)
        if cid is None:
            missing += 1
            say(f"  conjunto inicial: NÃO ACHEI {ref}")
            continue
        run = con.execute("INSERT INTO snow_runs(study,iteration,parent_id,direction,source,found,complete,note) "
                          "VALUES(?,0,NULL,'start','protocol',1,1,?)", (study, ref)).lastrowid
        con.execute("INSERT OR IGNORE INTO snow_links(run_id,candidate_id) VALUES(?,?)", (run, cid))
        con.commit()
        say(f"  conjunto inicial: #{cid} {ref[:80]}")
    return missing


# ---------------------------------------------------------------- iteração

def expanded(con, study: str) -> set[tuple[int, str]]:
    """(artigo, direção) respondidos por todas as fontes (uma falha de rede fica pendente e é repetida)."""
    return {(r[0], r[1]) for r in con.execute(
        "SELECT parent_id, direction FROM snow_runs WHERE study=? AND complete=1 AND parent_id IS NOT NULL "
        "GROUP BY parent_id, direction HAVING count(DISTINCT source)>=?", (study, len(SOURCES)))}


def frontier(con, study: str, p: Protocol, from_title: bool = False) -> list[dict]:
    """Incluídos ainda não expandidos. Exige a triagem em dia."""
    phase = "title" if from_title else "fulltext"
    crit = p.criteria_hash()
    title = decisions(con, study, "title", crit)
    pending = [r["id"] for r in eligible(con, study, "title", p) if "final" not in title.get(r["id"], {})]
    if pending:
        raise SystemExit(f"lit-review: {len(pending)} artigos sem triagem por título; rode study screen title.")
    if phase == "fulltext":
        full = decisions(con, study, "fulltext", crit)
        pending = [r["id"] for r in eligible(con, study, "fulltext", p) if "final" not in full.get(r["id"], {})]
        if pending:
            raise SystemExit(f"lit-review: {len(pending)} artigos sem triagem por texto completo; rode study screen fulltext "
                             "(ou use study snowball --from title).")
    d = decisions(con, study, phase, crit)
    rows = [r for r in eligible(con, study, phase, p) if d.get(r["id"], {}).get("final", {}).get("decision") == "include"]
    done = expanded(con, study)
    return [dict(r) for r in rows if any((r["id"], x) not in done for x in DIRECTIONS)]


def iterate(con, study: str, p: Protocol, from_title: bool = False, say=print, accept_failures: bool = False) -> dict:
    """Uma iteração. Interrompida ou com falha de fonte, o comando seguinte termina a mesma antes de abrir outra."""
    if "snowballing" not in p.methods:
        raise SystemExit("lit-review: o protocolo não inclui snowballing.")
    missing = start_set(con, study, p, say)
    if missing:
        raise SystemExit(f"lit-review: {missing} artigos do conjunto inicial não foram achados; corrija known_papers.")
    if not records(con, study, p):
        raise SystemExit("lit-review: sem conjunto inicial (known_papers) nem resultados de busca.")
    key = f"snow_open:{study}"
    open_ = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if open_:
        state = json.loads(open_[0])
        wanted = set(state["ids"])
        todo = [r for r in records(con, study, p) if r["id"] in wanted]
        say(f"  retomando a iteração {state['iteration']}")
    else:
        todo = frontier(con, study, p, from_title)
        if not todo:
            return {"situacao": "saturado: nenhum incluído por expandir", "iteracoes": _last(con, study),
                    "fase": "title" if from_title else "fulltext"}
        state = {"iteration": _last(con, study) + 1, "ids": [r["id"] for r in todo], "from_title": from_title}
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, json.dumps(state)))
        con.commit()
    iteration = state["iteration"]
    before = {r["id"] for r in records(con, study, p) if r["batch"] < iteration}
    unavailable, failed = [], []
    for n, c in enumerate(todo, 1):
        for direction in DIRECTIONS:
            answered = {r[0] for r in con.execute("SELECT source FROM snow_runs WHERE study=? AND parent_id=? AND direction=? "
                                                  "AND complete=1", (study, c["id"], direction))}
            for name, fn in SOURCES.items():
                if name in answered:
                    continue
                try:
                    items = fn(c, direction, p.max_per_paper)
                except TooMany as e:
                    _record(con, study, iteration, c["id"], direction, name, [], False, str(e))
                    failed.append((c["id"], direction, name))
                    say(f"  #{c['id']} {direction} {name}: {e}; aumente max_per_paper (study approve --reason) para expandir")
                    continue
                except ERRORS as e:
                    obs.error("study.snowball", e, source=name, direction=direction, candidate_id=c["id"])
                    _record(con, study, iteration, c["id"], direction, name, [], False, f"{type(e).__name__}: {str(e)[:200]}")
                    failed.append((c["id"], direction, name))
                    say(f"  #{c['id']} {direction} {name}: ERRO {type(e).__name__}: {str(e)[:120]}")
                    continue
                _record(con, study, iteration, c["id"], direction, name, items or [], True,
                        "" if items is not None else UNAVAILABLE)
            got = con.execute("SELECT 1 FROM snow_runs WHERE study=? AND parent_id=? AND direction=? AND complete=1 AND note=''",
                              (study, c["id"], direction)).fetchone()
            if not got:
                unavailable.append((c["id"], direction))
        say(f"  iteração {iteration}: {n}/{len(todo)} artigos expandidos")
    new = len({r["id"] for r in records(con, study, p)} - before)
    out = {"iteracao": iteration, "expandidos": len(todo), "artigos_novos": new, "sem_lista_em_nenhuma_fonte": unavailable}
    if failed and not accept_failures:
        return out | {"falhas": failed, "proximo": "rode study snowball de novo para completar esta iteração "
                                                   "(--force aceita a falha e a registra como lacuna)"}
    for cid, direction, name in failed:  # lacuna aceita pelo usuário: deixa de bloquear e continua no registro
        _record(con, study, iteration, cid, direction, name, [], True, "falha aceita pelo usuário")
    con.execute("DELETE FROM meta WHERE key=?", (key,))
    con.commit()
    return out | {"proximo": "study screen title" if new else "nenhum artigo novo: a busca por citações saturou"}


def _last(con, study: str) -> int:
    return con.execute("SELECT coalesce(max(iteration), 0) FROM snow_runs WHERE study=?", (study,)).fetchone()[0]


def table(con, study: str, p: Protocol) -> list[dict]:
    """Por iteração: expandidos, retornados, novos únicos, incluídos e listas indisponíveis."""
    rows = records(con, study, p)
    inc = {r["id"] for r in included(con, study, p)[0]}
    out = []
    for i in range(0, _last(con, study) + 1):
        runs = con.execute("SELECT * FROM snow_runs WHERE study=? AND iteration=?", (study, i)).fetchall()
        new = [r for r in rows if r["batch"] == i]
        pairs = {(r["parent_id"], r["direction"]) for r in runs if r["parent_id"]}
        answered = {(r["parent_id"], r["direction"]) for r in runs if r["complete"] and not r["note"]}
        out.append({"iteration": i, "expanded": len({c for c, _ in pairs}),
                    "backward": sum(r["found"] for r in runs if r["direction"] == "backward"),
                    "forward": sum(r["found"] for r in runs if r["direction"] == "forward"),
                    "new": len(new), "included": sum(r["id"] in inc for r in new), "unanswered": len(pairs - answered)})
    return out
