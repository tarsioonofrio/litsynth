"""Semantic Scholar as a database: boolean conversion, token pagination with an approximate total, declaration and replay."""
import httpx
import pytest

from litsynth import obs, record
from litsynth.study import flow, manual, prisma, protocol, querystring, replay, search
from litsynth.tools.search import common, semanticscholar
from test_methods import make, setup


@pytest.mark.parametrize("plain,native", [
    ('("spiking neural network" OR SNN) AND FPGA', '(("spiking neural network" | SNN) + FPGA)'),
    ("a OR b AND c", "(a | (b + c))"),
    ("a AND NOT survey", "(a + -survey)"),
    ('event-based AND "x"', '("event-based" + x)'),
    ('TITLE-ABS-KEY("a b" AND c)', '("a b" + c)'),
    ("neuro* AND a", None),
    ("a b", None),
])
def test_conversion(plain, native):
    assert querystring.convert(plain, "semanticscholar") == native


def test_a_default_database_without_a_key_and_boolean_words_are_refused(monkeypatch):
    monkeypatch.delenv("SEMANTIC_SCHOLAR_API_KEY", raising=False)
    assert "semanticscholar" in protocol.available()
    p = make(queries=[{"source": "semanticscholar", "query": "a AND b"}])
    assert any(x.startswith("semanticscholar:") for x in p.problems())


def test_pages_follow_the_token_past_a_wrong_total_then_are_declared_and_replayed(tmp_path, monkeypatch):
    asked = []

    def request(method, url, params=None, **kw):
        asked.append(dict(params))
        n, token = (len(asked), None) if params.get("token") else (len(asked), "next")
        paper = {"title": f"Paper {n}", "year": 2024, "externalIds": {"DOI": f"10.1/{n}"}, "abstract": "text",
                 "authors": [{"name": "Ana"}]}
        return httpx.Response(200, json={"total": 1, "data": [paper], "token": token}, request=httpx.Request(method, url, params=params))

    monkeypatch.setattr(httpx, "request", request)
    monkeypatch.setattr(semanticscholar, "throttle", lambda *a: None)
    monkeypatch.setattr(common, "throttle", lambda *a: None)
    con = setup(tmp_path, make(methods=["mapping"], human_check=False, queries=[{"source": "semanticscholar", "query": "(a + b)"}]))
    obs.init(tmp_path, "test")
    p = protocol.require(con, "main")
    assert search.run_queries(con, tmp_path / "cache", "main", p, lambda _: None)["complete_queries"] == 1
    run, = search.runs(con, "main", p)
    assert (run["total"], run["retrieved"]) == (2, 2) and [a.get("token") for a in asked] == [None, "next"]
    assert "approximate total" in "\n".join(manual.limitations(con, "main", p.queries))
    assert "Semantic Scholar" in prisma.build(con, tmp_path, "main", p, flow.numbers(con, "main", p)).read_text()
    found, rep = replay.Results(), record.Replay(tmp_path)
    (tmp_path / "replay").mkdir()
    with record.replaying(rep):
        replay._search(replay.Source(con, tmp_path, tmp_path, None), "main", rep, tmp_path / "replay", found)
    assert [(stage, state) for stage, state, _, _ in found.rows] == [("search", replay.SAME)], found.rows
