"""Crossref and MDPI: no boolean search there, so the top results are examined and the query is applied by the tool."""
import httpx
import pytest

from litsynth import obs, record
from litsynth.study import edit, flow, prisma, protocol, ranked, replay, search
from litsynth.tools.search import crossref

from test_methods import make, setup


def test_the_boolean_query_is_applied_by_the_tool():
    tree = ranked.parse('("soft-max" OR softmax*) AND "field programmable" NOT survey')
    assert ranked.matches(tree, "A Soft Max unit for Field-Programmable arrays")
    assert ranked.matches(tree, "Softmaxes on field programmable logic")
    assert not ranked.matches(tree, "A survey: softmax on field programmable logic")
    assert not ranked.matches(tree, "softmax on programmable fields")
    assert ranked.searches(tree) == ["soft-max field programmable", "softmax field programmable"]
    assert len(ranked.searches(ranked.parse("(a OR b) AND (c OR d OR e)"))) == 6 and ranked.depth(1000, 6) == 167
    assert ranked.depth(1000, 60) == 50 and ranked.depth(10, 4) == 10
    with pytest.raises(ValueError, match="combinations"):
        ranked.searches(ranked.parse(" AND ".join(["(a OR b OR c)"] * 5)))
    assert ranked.matches(ranked.parse("a OR b AND c"), "a") and not ranked.matches(ranked.parse("(a OR b) AND c"), "a")
    for bad in ("softmax fpga", "(a OR b", "a AND", "TITLE(a)"):
        with pytest.raises(ValueError):
            ranked.parse(bad)


def test_crossref_item():
    it = crossref.item({"title": ["A <i>B</i> &amp; C"], "DOI": "10.3390/x", "issued": {"date-parts": [[2024, 1]]},
                        "abstract": "<jats:title>Abstract</jats:title><jats:p>We do <jats:italic>it</jats:italic>.</jats:p>",
                        "author": [{"given": "Ana", "family": "Silva"}, {"name": "Group"}]}, "mdpi")
    assert it["title"] == "A B & C" and it["abstract"] == "We do it ." and it["year"] == 2024
    assert it["authors"] == "Ana Silva; Group" and it["source"] == "mdpi"


def test_top_results_filtered_recorded_declared_and_replayed(tmp_path, monkeypatch):
    works = [{"title": ["Softmax on FPGA"], "DOI": "10.3390/1", "abstract": "x", "issued": {"date-parts": [[2024]]}},
             {"title": ["A unit"], "DOI": "10.3390/2", "issued": {"date-parts": [[2023]]}},  # abstract found by DOI
             {"title": ["Unrelated"], "DOI": "10.3390/3", "abstract": "softmax only", "issued": {"date-parts": [[2023]]}},
             {"title": ["Softmax FPGA beyond the cut"], "DOI": "10.3390/4", "abstract": "x"}]
    asked = []

    def request(method, url, params=None, **kw):
        asked.append(params)
        found = works[params["offset"]:params["offset"] + params["rows"]]
        return httpx.Response(200, json={"message": {"items": found, "total-results": 50 if params["offset"] < 4 else 4}},
                              request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "request", request)
    monkeypatch.setattr(crossref, "throttle", lambda *a: None)
    monkeypatch.setattr(search, "ABSTRACT_SOURCES", (("openalex", lambda dois: {"10.3390/2": "softmax in an fpga"}, 50),))
    p = make(methods=["mapping"], human_check=False, crossref_top=3, queries=[{"source": "mdpi", "query": "softmax AND fpga"}])
    con = setup(tmp_path, p)
    obs.init(tmp_path, "test")
    p = protocol.require(con, "main")
    said = []
    assert search.run_queries(con, tmp_path / "cache", "main", p, said.append)["complete_queries"] == 1
    assert asked[0]["filter"] == "prefix:10.3390" and asked[0]["query.bibliographic"] == "softmax fpga" and "mailto" not in asked[0]
    assert "2 satisfy the query among 3 works examined in 1 word search(es)" in "\n".join(said)
    run, = search.runs(con, "main", p)
    assert (run["total"], run["retrieved"], run["top"]) == (50, 2, 3)
    lines = "\n".join(protocol.amendments(con, "main"))
    assert "no boolean search" in lines and "not exhaustive" in lines and "0 of those examined had no abstract" in lines
    assert "10.3390" in prisma.build(con, tmp_path, "main", p, flow.numbers(con, "main", p)).read_text()
    found, rep = replay.Results(), record.Replay(tmp_path)
    (tmp_path / "replay").mkdir()
    with record.replaying(rep):
        replay._search(replay.Source(con, tmp_path, tmp_path, None), "main", rep, tmp_path / "replay", found)
    assert [(stage, state) for stage, state, _, _ in found.rows] == [("search", replay.SAME)], found.rows
    # examining more is another search: the previous run no longer counts
    edit.apply(con, tmp_path, "main", "crossref_top", "4", "more")
    assert not search.runs(con, "main", protocol.require(con, "main"))


def test_only_when_asked_and_added_later(tmp_path):
    assert protocol.asked_for("Search Crossref and MDPI.") == ("crossref", "mdpi")
    assert protocol.available() and not set(protocol.available()) & set(ranked.SOURCES)
    con = setup(tmp_path, make(methods=["mapping"], human_check=False, queries=[{"source": "openalex", "query": '"softmax" AND fpga'}]))
    edit.apply(con, tmp_path, "main", "queries.+", "crossref", "also Crossref")
    assert protocol.require(con, "main").queries[1].source == "crossref"
    with pytest.raises(SystemExit):
        edit.apply(con, tmp_path, "main", "queries.+", "mdpi: softmax fpga", "bad")
