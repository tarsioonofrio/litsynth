"""From the user's text to the plan: collection and analysis inferred, literal string and seeds, all confirmed on one screen."""
import pytest

from litsynth.db import connect
from litsynth.study import guide, protocol, querystring, recovery, search

STRING = '(softmax OR "linear attention") AND (hardware OR FPGA) AND NOT survey'


def model_returns(monkeypatch, **kw):
    base = dict(methods=["mapping", "snowballing"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"],
                queries=[{"source": s, "query": "x"} for s in ("scopus", "openalex", "arxiv", "semanticscholar")])
    seen = []

    def model(name, system, user, schema, **k):
        seen.append(user)
        return protocol.Protocol(**(base | kw))

    monkeypatch.setattr(protocol, "chat_model", model)
    return seen


def test_string_conversion():
    assert querystring.convert(STRING, "scopus") == f"TITLE-ABS-KEY({STRING})"
    assert querystring.convert(STRING, "openalex") == '(softmax OR "linear attention") AND (hardware OR FPGA) NOT survey'
    got = querystring.convert('a AND ("b c" OR d) AND NOT e', "arxiv")
    assert got == '(ti:a OR abs:a) AND ((ti:"b c" OR abs:"b c") OR (ti:d OR abs:d)) ANDNOT (ti:e OR abs:e)'
    full = 'TITLE-ABS-KEY(("a" OR "b") AND "c")'
    assert querystring.convert(full, "scopus") == full and querystring.convert(full, "openalex") == '("a" OR "b") AND "c"'
    scopus_only = 'TITLE(a) AND PUBYEAR > 2020'
    assert querystring.convert(scopus_only, "scopus") == scopus_only and querystring.convert(scopus_only, "arxiv") is None
    for bad in ("large language model AND fpga", "soft* AND hardware", "(a AND b", "x, y"):
        assert querystring.convert(bad, "openalex") is None, bad
    assert querystring.written(STRING, "use a string:\n(softmax OR “linear attention”) AND\n(hardware OR FPGA)  AND NOT survey. obrigado")
    assert not querystring.written(STRING + " OR gpu", f"minha string: {STRING}")
    assert querystring.looks_like_query('("a") AND ("b")') and not querystring.looks_like_query("quero A e B")


def test_user_string_prevails_over_the_model(tmp_path, monkeypatch):
    model_returns(monkeypatch, user_queries=[STRING, '("inventada") AND ("pelo modelo")'])
    path = protocol.propose(tmp_path, "main", None, f"USER: quero um mapeamento com snowballing. String: {STRING}", "m")
    p = protocol.Protocol.model_validate_json(path.read_text())
    assert p.user_queries == [STRING] and p.methods == ["mapping", "snowballing"]
    assert {q.source for q in p.queries} == {"scopus", "openalex", "arxiv", "semanticscholar"} and all(q.origin == "string" for q in p.queries)
    assert [q.query for q in p.queries if q.source == "scopus"] == [f"TITLE-ABS-KEY({STRING})"]
    # an adjustment that does not touch the search keeps the string; one that changes it becomes an Advisor proposal
    model_returns(monkeypatch, user_queries=[], queries=[q.model_dump() for q in p.queries])
    same = protocol.Protocol.model_validate_json(protocol.propose(tmp_path, "main", None, "USER: tire surveys", "m", previous=p).read_text())
    assert same.user_queries == [STRING] and all(q.origin == "string" for q in same.queries)
    model_returns(monkeypatch, user_queries=['(outra) AND (coisa)'], queries=[{"source": "arxiv", "query": "abs:outra"}])
    new = protocol.Protocol.model_validate_json(protocol.propose(tmp_path, "main", None, "USER: mude a busca", "m", previous=p).read_text())
    assert new.user_queries == [] and [q.origin for q in new.queries] == [""]


def test_default_analysis_and_snowballing_only(tmp_path, monkeypatch):
    model_returns(monkeypatch, methods=["snowballing"], queries=[], known_papers=["Paper Semente Dado"])
    path = protocol.propose(tmp_path, "main", None, "USER: só snowballing a partir de Paper Semente Dado", "m")
    p = protocol.Protocol.model_validate_json(path.read_text())
    assert p.methods == ["snowballing", "review"] and p.queries == [] and p.known_papers == ["Paper Semente Dado"]


def test_confirmation_screen(tmp_path, monkeypatch):
    model_returns(monkeypatch, user_queries=[STRING], known_papers=["Efficient Attention Paper"])
    monkeypatch.setattr(search, "count", lambda q: 10)
    text = f"quero um mapeamento da área, semente: Efficient Attention Paper. Minha string: {STRING}"
    said, replies = [], iter([text, "p"])
    guide.run(connect(tmp_path / "x.db"), tmp_path, {"models": {"advisor": "a"}}, "main", ask=lambda p: next(replies), say=said.append)
    screen = "\n".join(said)
    assert "database search (you asked)" in screen and "snowballing: references and citations (my suggestion)" in screen
    assert "mapping of the area (you asked)" in screen and "systematic review" not in screen
    assert "Seeds you gave (1)" in screen and "Efficient Attention Paper" in screen
    assert "Your search string:" in screen and STRING in screen.replace("\n    ", " ") and "scopus: TITLE-ABS-KEY(" in screen
    assert "ADAPTED" not in screen


def test_too_broad_string_is_not_replaced_without_asking(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    p = protocol.Protocol(methods=["mapping"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"],
                          queries=[{"source": "openalex", "query": '"a"', "origin": "string"}], max_per_query=5, user_queries=['"a"'])
    (protocol.folder(tmp_path, "main") / "protocol.json").write_text(p.model_dump_json())
    protocol.approve(con, tmp_path, "main")
    monkeypatch.setattr(search, "PAGES", {"openalex": lambda q, pos: ([], 900 if q == '"a"' else 3, None)})
    monkeypatch.setattr(recovery, "chat_model", lambda *a, **k: recovery.Advice(diagnosis="ampla", new_query='"a" AND "b"'))
    menus, said = [], []

    def ask(prompt):
        menus.append(prompt)
        return "p"

    g = guide.Guide(con, tmp_path, {"models": {"advisor": "a"}}, ask=ask, say=said.append)
    with pytest.raises(guide.Pause):
        g.search("main", p)
    assert len(menus) == 1 and "YOUR search string" in "\n".join(said) and protocol.require(con, "main").queries[0].query == '"a"'
