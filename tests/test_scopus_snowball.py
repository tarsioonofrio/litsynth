"""Snowballing com o Scopus como fonte primária (API falsa)."""
import httpx
import pytest

from litsynth.study import flow, guide, screen, snowball
from litsynth.tools.search import openalex, scopus
from litsynth.tools.search.common import add_candidates

from test_methods import make, screening, setup


def response(status=200, data=None):
    return httpx.Response(status, json=data or {}, request=httpx.Request("GET", "https://api.elsevier.com/x"))


def results(entries, total=None, nxt=None):
    return response(data={"search-results": {"entry": entries, "opensearch:totalResults": str(len(entries) if total is None else total),
                                             "cursor": {"@next": nxt}}})


def entry(n):
    return {"eid": f"2-s2.0-{n}", "dc:title": f"Indexed softmax paper number {n}", "dc:description": "abstract", "prism:coverDate": "2022-01-01"}


def test_referencias_paginadas_e_nao_resolvidas(monkeypatch):
    refs = [{"scopus-eid": f"2-s2.0-{i}", "title": f"Indexed softmax paper number {i}"} for i in range(1, 51)]
    refs.append({"scopus-eid": "2-s2.0-99", "sourcetitle": "An unresolved reference about softmax"})
    starts = []

    def pages(eid, start=1):
        starts.append(start)
        return response(data={"abstracts-retrieval-response": {"references": {
            "@total-references": str(len(refs)), "reference": refs[start - 1:start + 39]}}})

    def search(params, url=scopus.URL):
        return results([entry(int(x[len("EID(2-s2.0-"):-1])) for x in params["query"].split(" OR ")])

    monkeypatch.setattr(scopus, "references", pages)
    monkeypatch.setattr(scopus, "request", search)
    got = snowball.scopus_neighbours({"eid": "2-s2.0-500", "title": "x"}, "backward", 2000)
    assert starts == [1, 41] and len(got) == 51 and got[0]["abstract"] == "abstract"
    assert got[-1]["title"] == "An unresolved reference about softmax" and got[-1]["year"] is None
    monkeypatch.setattr(snowball, "_oa_find", lambda c: {"w": 1})
    monkeypatch.setattr(openalex, "item", lambda w: {"title": "other", "abstract": "found", "doi": "10.1/z", "year": 2020})
    snowball.complete_records(got, lambda s: None)
    assert got[-1]["abstract"] == "found" and got[-1]["year"] == 2020 and got[-1]["title"].startswith("An unresolved")
    with pytest.raises(snowball.TooMany):
        snowball.scopus_neighbours({"eid": "2-s2.0-500", "title": "x"}, "backward", 10)
    monkeypatch.setattr(scopus, "references", lambda *a: response(403))
    with pytest.raises(snowball.NoAccess):
        snowball.scopus_neighbours({"eid": "2-s2.0-500", "title": "x"}, "backward", 2000)
    monkeypatch.setattr(scopus, "references", lambda *a: response(404))
    assert snowball.scopus_neighbours({"eid": "2-s2.0-500", "title": "x"}, "backward", 2000) is None


def test_citacoes_com_cursor_e_artigo_fora_do_scopus(monkeypatch):
    def search(params, url=scopus.URL):
        if params["query"].startswith("REF("):
            return results([entry(1)], 2, "b") if params["cursor"] == "*" else results([entry(2)], 2, "c")
        return results([])

    monkeypatch.setattr(scopus, "request", search)
    assert len(snowball.scopus_neighbours({"eid": "2-s2.0-5", "title": "x"}, "forward", 100)) == 2
    assert snowball.scopus_neighbours({"doi": "10.1/none", "title": "A preprint nobody indexed"}, "forward", 100) is None


def test_sem_ano_nao_duplica(tmp_path):
    con = setup(tmp_path, make(methods=["snowballing"]))
    con.execute("INSERT INTO candidates(id,title,year) VALUES(50,'Same softmax title',2021)")
    ids = []
    assert add_candidates(con, [{"title": "Same softmax title", "year": None}], ids) == (0, 1) and ids == [50]


def world(tmp_path, monkeypatch, scopus_fn):
    p = make(methods=["snowballing"])
    con = setup(tmp_path, p)
    screening(monkeypatch)
    asked = []

    def other(name):
        def get(c, direction, limit):
            asked.append((name, direction))
            return []
        return get

    monkeypatch.setattr(snowball, "PRIMARY", {"scopus": scopus_fn})
    monkeypatch.setattr(snowball, "SOURCES", {"semanticscholar": other("s2"), "openalex": other("oa")})
    monkeypatch.setattr(snowball, "_scopus_find", lambda c, view="STANDARD": None)
    snowball.start_set(con, "main", p, lambda *a: None)
    screen.screen(con, "main", p, "title", {"A": "A", "B": "B", "C": "C"}, lambda *a: None)
    return p, con, asked


def run(con, p, **kw):
    return snowball.iterate(con, "main", p, from_title=True, say=lambda *a: None, **kw)


def test_scopus_atende_sozinho(tmp_path, monkeypatch):
    p, con, asked = world(tmp_path, monkeypatch, lambda c, d, n: [])
    res = run(con, p)
    assert "failures" not in res and not asked and snowball.expanded(con, "main") == {(1, "backward"), (1, "forward")}
    text = flow.write_flow(con, tmp_path, "main", p).read_text()
    assert "Primary source: Scopus" in text and "| backward | Scopus (0) | — |" in text


@pytest.mark.parametrize("problem", ["absent", "denied"])
def test_alternativas_quando_o_scopus_nao_tem(tmp_path, monkeypatch, problem):
    def fn(c, d, n):
        if problem == "denied":
            raise snowball.NoAccess("401")
        return None

    p, con, asked = world(tmp_path, monkeypatch, fn)
    assert "failures" not in run(con, p) and len(asked) == 4
    assert snowball.expanded(con, "main") == {(1, "backward"), (1, "forward")}
    text = flow.write_flow(con, tmp_path, "main", p).read_text()
    assert ("access denied" if problem == "denied" else "paper or list not available") in text


def test_falha_passageira_nao_troca_de_fonte(tmp_path, monkeypatch):
    monkeypatch.setattr(snowball, "RETRY_WAITS", (0, 0))
    calls, down = [], {"on": True}

    def fn(c, d, n):
        calls.append(d)
        if down["on"]:
            raise RuntimeError("503")
        return []

    p, con, asked = world(tmp_path, monkeypatch, fn)
    res = run(con, p)
    assert res["scopus_failed"] == 2 and len(calls) == 6 and not asked and not snowball.expanded(con, "main")
    down["on"] = False
    assert "failures" not in run(con, p) and not asked


def test_falha_aceita_usa_alternativas(tmp_path, monkeypatch):
    def fn(c, d, n):
        raise RuntimeError("429")

    p, con, asked = world(tmp_path, monkeypatch, fn)
    run(con, p)
    assert "failures" not in run(con, p, accept_failures=True) and len(asked) == 4
    assert snowball.expanded(con, "main") == {(1, "backward"), (1, "forward")}
    assert "failure accepted" in flow.write_flow(con, tmp_path, "main", p).read_text()


def test_sem_chave_o_scopus_nao_e_consultado(monkeypatch):
    monkeypatch.setattr(snowball, "PRIMARY", {"scopus": None})
    assert list(snowball.primary()) == ["scopus"]
    monkeypatch.delenv("ELSEVIER_API_KEY")
    assert snowball.primary() == {}
