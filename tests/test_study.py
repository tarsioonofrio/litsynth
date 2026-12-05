"""Studies with a method: protocol, complete search, abstracts, screening with tie-break, sample and flow (no network or models)."""
import csv

import pytest

from litsynth.db import connect
from litsynth.study import commands, flow, protocol, screen, search
from conftest import unlinked

QUERIES = [{"source": "scopus", "query": 'TITLE-ABS-KEY("softmax" AND "accelerator")'},
           {"source": "openalex", "query": '("softmax") AND (accelerator OR hardware)'},
           {"source": "arxiv", "query": "abs:softmax AND abs:accelerator"}]


def make(**kw):
    base = dict(methods=["mapping"], question="What exists?", research_questions=["Which techniques?"], inclusion=["About softmax."],
                exclusion=["Training only."], queries=QUERIES, sample_min=4, known_papers=["Paper 1", "10.1/nowhere"], human_check=True,
                mapping_reading="fulltext")  # these tests follow the study through the full texts
    return protocol.Protocol(**(base | kw))


def approve(con, root, p, reason=""):
    (protocol.folder(root, "main") / "protocol.json").write_text(p.model_dump_json())
    return protocol.approve(con, root, "main", reason)


def fake_pages(monkeypatch, totals):
    def page(source):
        def get(query, pos):
            n, total = pos or 0, totals[source]
            items = [{"title": f"Paper {i}", "doi": f"10.1/{i}", "year": 2024, "abstract": "" if i == 3 else f"abs {i}", "source": source}
                     for i in range(n, min(n + 4, total))]
            return items, total, n + 4 if n + 4 < total else None
        return get

    monkeypatch.setattr(search, "PAGES", {s: page(s) for s in totals})


def test_protocol_freezes_and_requires_reason(tmp_path):
    con = connect(tmp_path / "x.db")
    with pytest.raises(SystemExit, match="incomplete"):
        approve(con, tmp_path, make(inclusion=[], queries=[{"source": "arxiv", "query": "(softmax"}]))
    with pytest.raises(SystemExit, match="PICOC|picoc"):
        approve(con, tmp_path, make(methods=["review"]))
    assert approve(con, tmp_path, make()) == (1, [])
    assert approve(con, tmp_path, make()) == (1, [])
    with pytest.raises(SystemExit, match="reason"):
        approve(con, tmp_path, make(exclusion=["Other."]))
    assert approve(con, tmp_path, make(exclusion=["Other."]), "piloto mostrou ruído") == (2, ["exclusion"])
    assert "piloto mostrou ruído" in protocol.render(con, "main")
    assert make().criteria_hash() != make(exclusion=["Other."]).criteria_hash() == make(exclusion=["Other."], seed=9).criteria_hash()
    assert protocol.parse_methods("SLR, mapeamento") == ["review", "mapping"]


def test_advisor_does_not_invent_known_articles(tmp_path, monkeypatch):
    monkeypatch.setattr(protocol, "chat_model", lambda *a, **k: make(known_papers=["Real Paper", "Invented Paper"], sample_min=1,
                                                                     year_to=0, research_questions=["MQ1: Which?"]))
    path = protocol.propose(tmp_path, "main", ["mapping"], "start from Real Paper please", "m")
    p = protocol.Protocol.model_validate_json(path.read_text())
    assert p.known_papers == ["Real Paper"] and p.sample_min == 30 and p.year_to is None and p.research_questions == ["Which?"]


def test_complete_search_without_silent_cut(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    fake_pages(monkeypatch, {"scopus": 10, "openalex": 6, "arxiv": 50})
    p = make(max_per_query=20)
    said = []
    res = search.run_queries(con, tmp_path / "cache", "main", p, said.append)
    assert res == {"complete_queries": 2, "with_problem": 1} and any("50 results > 20" in s for s in said)
    assert len(search.records(con, "main", p)) == 10
    with pytest.raises(SystemExit, match="incomplete"):
        screen.screen(con, "main", p, "title", {})
    assert search.known_found(con, "main", p) == [("Paper 1", True), ("10.1/nowhere", False)]
    fake_pages(monkeypatch, {"scopus": 10, "openalex": 6, "arxiv": 5})
    assert search.run_queries(con, tmp_path / "cache", "main", p, said.append)["complete_queries"] == 3


def test_abstracts_by_source(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    for i in (1, 2, 3):
        con.execute("INSERT INTO candidates(id,title,doi,abstract) VALUES(?,?,?,'')", (i, f"t{i}", f"10.1/{i}"))

    def broken(dois):
        raise RuntimeError("fora do ar")

    monkeypatch.setattr(search, "ABSTRACT_SOURCES", (("a", lambda d: {"10.1/1": "um"}, 25), ("b", broken, 25),
                                                     ("c", lambda d: {"10.1/2": "dois", "10.1/9": "x"}, 25)))
    res = search.fill_abstracts(con, con.execute("SELECT * FROM candidates").fetchall(), lambda *a: None)
    assert res == {"fetched": {"a": 1, "c": 1}, "without_abstract": 1, "total": 3}


def test_screening_tie_break_sample_and_flow(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    fake_pages(monkeypatch, {"scopus": 12, "openalex": 4, "arxiv": 4})
    p = make()
    approve(con, tmp_path, p)
    search.run_queries(con, tmp_path / "cache", "main", p, lambda *a: None)
    ids = [r["id"] for r in search.records(con, "main", p)]
    calls = []

    def model(name, system, user, schema, **kw):
        calls.append((name, schema.__name__))
        if schema is screen.Votes:
            got = [int(x.split("]")[0]) for x in user.split("[id ")[1:]]
            # even ids included; reviewer B diverges on id 1
            return schema(votes=[screen.Vote(id=i, decision="include" if i % 2 == 0 or (name == "B" and i == 1) else "exclude",
                                             criterion="E1", reason="r") for i in got] + [screen.Vote(id=999, decision="include")])
        return schema(decision="include", reason="desempate")

    monkeypatch.setattr(screen, "chat_model", model)
    models = {"A": "A", "B": "B", "C": "C"}
    res = screen.screen(con, "main", p, "title", models, lambda *a: None)
    assert res["articles"] == 12 and res["pending"] == 0 and res["tie_breaks"] == 1 and res["included"] == 7
    assert [c for c in calls if c[0] == "C"] == [("C", "Ruling")]
    n = len(calls)
    screen.screen(con, "main", p, "title", models, lambda *a: None)
    assert len(calls) == n and not con.execute("SELECT 1 FROM decisions WHERE candidate_id=999").fetchone()
    assert 0 < screen.kappa([("include", "include"), ("exclude", "exclude"), ("exclude", "include")]) < 1

    with pytest.raises(SystemExit, match="sample"):
        screen.screen(con, "main", p, "fulltext", models, lambda *a: None)
    path = screen.draw_sample(con, tmp_path, "main", "title", p)
    table = list(csv.reader(path.open()))
    assert len(table) - 1 >= 4 and "desempate" not in path.read_text() and 1 in [int(r[0]) for r in table[1:]]
    with pytest.raises(SystemExit, match="missing valid answers"):
        screen.check_sample(con, "main", "title", p, path)
    truth = {c: screen.decisions(con, "main", "title", p.criteria_hash())[c]["final"]["decision"] for c in ids}
    with path.open("w", newline="") as fh:  # as a spreadsheet in some locales would save
        w = csv.writer(fh, delimiter=";")
        w.writerows([table[0]] + [[r[0], truth[int(r[0])][0], *r[2:]] for r in table[1:]])
    assert screen.check_sample(con, "main", "title", p, path)["passed"]
    assert screen.screen(con, "main", p, "fulltext", models, lambda *a: None)["articles"] == 0  # no PDFs yet
    text = unlinked(flow.write_flow(con, tmp_path, "main", p).read_text())
    assert "| Unique records | 12 |" in text and "| Duplicates removed | 8 |" in text and "| Full texts not retrieved | 7 |" in text
    assert "NOT FOUND" in text and "passed" in text
    assert not screen.unchecked(con, "main", "title", p)
    con.execute("INSERT INTO candidates(id,title,year,source) VALUES(99,'Late paper',2024,'x')")
    con.execute("INSERT INTO hits VALUES((SELECT max(id) FROM query_runs),99)")
    screen.screen(con, "main", p, "title", models, lambda *a: None)
    assert screen.unchecked(con, "main", "title", p) == [0]  # a new article asks for its own sample
    again = list(csv.reader(screen.draw_sample(con, tmp_path, "main", "title", p).open()))
    assert [r[0] for r in again[1:]] == ["99"]
    changed = make(exclusion=["Other."])  # new criteria invalidate the old decisions
    assert flow.numbers(con, "main", changed)["phases"]["title"]["decided"] == 0


def test_wrong_argument_does_not_crash(tmp_path):
    con = connect(tmp_path / "x.db")
    with pytest.raises(SystemExit, match="invalid choice"):
        commands.run(con, tmp_path, {}, ["bogus"])
    with pytest.raises(SystemExit, match="approved protocol"):
        commands.run(con, tmp_path, {}, ["search"])


def test_protocol_fixes_appear_in_limitations(tmp_path):
    p = make(methods=["mapping"], research_questions=["r"], inclusion=["i"], exclusion=["e"],
             queries=[{"source": "openalex", "query": '"a"'}, {"source": "arxiv", "query": "abs:a"}])
    con = connect(tmp_path / "x.db")
    path = protocol.folder(tmp_path, "main") / "protocol.json"
    for version, reason in ((p, ""), (p.model_copy(update={"queries": p.queries[1:]}), "correção automática da busca (openalex)"),
                            (p.model_copy(update={"queries": p.queries[1:], "deep_limit": 5}), "tamanho da redação"),
                            (p.model_copy(update={"queries": p.queries[1:], "deep_limit": 5, "year_from": 2025}),
                             f"{protocol.POST_HOC}: from 2025")):
        path.write_text(version.model_dump_json())
        protocol.approve(con, tmp_path, "main", reason)
    got = protocol.amendments(con, "main")
    assert len(got) == 2 and "version 2: database(s) removed from the search: openalex" in got[0] and "queries changed" not in got[0]
    assert "correção automática" in got[0] and got[1].startswith("- Post hoc amendment, version 4: publication years changed")
