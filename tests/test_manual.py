"""IEEE Xplore and ACM: searched by the person, exported and imported (no API, no access to the sites)."""
import pytest

from litsynth import obs, record
from litsynth.study import commands, edit, flow, guide, manual, prisma, protocol, querystring, replay, search

from test_guide import CFG
from test_methods import make, setup


@pytest.fixture(autouse=True)
def _nothing_in_the_open_databases(monkeypatch):
    monkeypatch.setattr(search, "_publisher_elsewhere", lambda *a, **k: ([], 0, None))

BIB = r"""@inproceedings{10.1145/1.2,
author = {Doe, Jane and M\"{u}ller, Jos\'{e}},
title = {A {Softmax} Unit on {FPGA} \& more},
year = {2024},
doi = {10.1145/1.2},
booktitle = {Proceedings of X},
abstract = {We build it. Contact a@b.org {nested {braces}}.},
}

@article{k2, title = "Second paper", year = 2023, journal = "ACM Trans. Y"}
"""
CSV = ('﻿"Document Title","Authors","Publication Title","Publication Year","Abstract","DOI"\n'
       '"Third paper","A. One; B. Two","IEEE Access","2022","An abstract, with comma","10.1109/3"\n')
RIS = "TY  - CONF\nTI  - Fourth paper\nAU  - Roe, Richard\nPY  - 2021///\nT2  - Conf Z\nDO  - 10.1109/4\nAB  - Long\nabstract\nER  - \n"


def test_the_three_formats():
    a, b = manual.parse(BIB.encode(), "acm")
    assert a["title"] == "A Softmax Unit on FPGA & more" and a["authors"] == "Jane Doe; José Müller" and a["year"] == 2024
    assert a["abstract"].endswith("nested braces.") and a["source"] == "acm" and b["venue"] == "ACM Trans. Y" and b["year"] == 2023
    c = manual.parse(CSV.encode(), "ieee")[0]
    assert (c["title"], c["year"], c["doi"], c["venue"]) == ("Third paper", 2022, "10.1109/3", "IEEE Access")
    d = manual.parse(RIS.encode(), "ieee")[0]
    assert (d["authors"], d["year"], d["abstract"]) == ("Richard Roe", 2021, "Long abstract")
    with pytest.raises(ValueError, match="RSS feed"):
        manual.parse(b'<?xml version="1.0"?>\n<rdf:RDF xmlns="http://purl.org/rss/1.0/"><item/></rdf:RDF>', "acm")
    for bad in (b"<!DOCTYPE html><p>blocked", b"a,b\n1,2\n", b"@article{k, title={cut"):
        with pytest.raises(ValueError):
            manual.parse(bad, "acm")


def test_link_and_when_the_databases_enter_a_plan():
    url = manual.search_url("ieee", '("a b" OR c) AND d', 2020, 2026)
    assert url.startswith("https://ieeexplore.ieee.org/search/") and "ranges=2020_2026_Year" in url and "%22a+b%22" in url
    assert "AfterYear=2020" in manual.search_url("acm", "x", 2020) and "BeforeYear" not in manual.search_url("acm", "x", 2020)
    assert protocol.asked_for("Search in Scopus, IEEE and ACM.") == ("ieee", "acm")
    assert protocol.asked_for("pesquise também no IEEE Xplore") == ("ieee",)
    assert protocol.asked_for("I care about IEEE 754 floating point.\nSearch recent work.") == ()
    assert protocol.asked_for("Search DBLP and Google Scholar too.") == ("dblp", "google_scholar")
    assert manual.by_hand("google_scholar") and manual.via("google_scholar") == "manual"
    assert manual.search_url("google_scholar", '"softmax" FPGA', 2020, 2026).startswith(
        "https://scholar.google.com/scholar?hl=en&q=%22softmax%22+FPGA&as_ylo=2020&as_yhi=2026")
    assert querystring.convert('("a" OR b) AND NOT c', "ieee") == '("a" OR b) NOT c'


def _study(tmp_path, **kw):
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "acm", "query": '"softmax" AND fpga'}], **kw)
    con = setup(tmp_path, p)
    obs.init(tmp_path, "test")
    return con, protocol.require(con, "main")


def test_guided_import_waits_checks_the_count_and_declares(tmp_path, monkeypatch):
    con, p = _study(tmp_path)
    monkeypatch.setattr(search, "PAGES", {})  # manual fallback must not request a publisher page
    monkeypatch.setattr(guide.search, "run_queries", lambda con, cache, study, p, say, failures:
                        failures.append({"source": "acm", "query": p.queries[0].query, "kind": "manual", "message": "fallback"})
                        or {"complete_queries": 0, "with_problem": 0})
    monkeypatch.setattr(guide.viewer, "open_url", lambda url: False)
    where = manual.folder(tmp_path, "main", "acm", p.queries[0].query)
    said, step = [], iter(range(99))

    def ask(prompt):
        n = next(step)
        if n == 0:
            return ""  # nothing there yet
        if n == 1:
            (where / "page1.bib").write_text(BIB)
            (where / "copy.bib").write_text(BIB)
            return ""
        if n == 2:
            return "3"  # the site showed one more
        if n == 3:
            return "accept"
        raise AssertionError(prompt)

    guide.Guide(con, tmp_path, CFG, ask=ask, say=said.append).search("main", p)
    text = "\n".join(said)
    assert "https://dl.acm.org/action/doSearch" in text and "No result read yet" in text and "shows 3 and I read 2" in text
    run, = search.runs(con, "main", p)
    assert (run["total"], run["retrieved"]) == (3, 2) and run["responses"]
    lines = "\n".join(protocol.amendments(con, "main"))
    assert "searched by a person" in lines and "(3 and 2)" in lines
    saved = [x for x in record.read_lines(record.responses_path(tmp_path)) if x["method"] == "FILE"]
    assert [x["url"] for x in saved] == ["copy.bib"]
    assert len(manual.recorded(tmp_path, "acm", [saved[0]["id"]])) == 2
    assert "searched by a person on the website" in prisma.build(con, tmp_path, "main", p, flow.numbers(con, "main", p)).read_text()
    found, rep = replay.Results(), record.Replay(tmp_path)  # the same records come out of the saved files, without the site
    (tmp_path / "replay").mkdir()
    with record.replaying(rep):
        replay._search(replay.Source(con, tmp_path, tmp_path, None), "main", rep, tmp_path / "replay", found)
    assert [(stage, state) for stage, state, _, _ in found.rows] == [("search", replay.SAME)], found.rows


def test_command_line_import_and_adding_the_database_later(tmp_path):
    con = setup(tmp_path, make(methods=["mapping"], human_check=False, queries=[{"source": "openalex", "query": '"softmax" AND fpga'}]))
    obs.init(tmp_path, "test")
    edit.apply(con, tmp_path, "main", "queries.+", "ieee", "also IEEE")
    p = protocol.require(con, "main")
    assert [(q.source, q.query) for q in p.queries][1] == ("ieee", '"softmax" AND fpga')
    f = tmp_path / "x.csv"
    f.write_text(CSV)
    with pytest.raises(SystemExit, match="nothing imported"):
        commands.import_export(con, "main", p, ["ieee", str(f)], 0, False, tmp_path)
    with pytest.raises(SystemExit, match="no acm query"):
        commands.import_export(con, "main", p, ["acm", str(f)], 1, False, tmp_path)
    assert "1 records imported, 1 new" in commands.import_export(con, "main", p, ["ieee", str(f)], 1, False, tmp_path)
    said = []
    search.run_queries(con, tmp_path / "cache", "main", protocol.require(con, "main").model_copy(update={"queries": p.queries[1:]}), said.append)
    assert not said  # already imported: nothing to wait for


def test_google_scholar_bibtex_import_is_recorded(tmp_path):
    p = make(methods=["mapping"], human_check=False,
             queries=[{"source": "google_scholar", "query": '"softmax" FPGA'}])
    con = setup(tmp_path, p)
    obs.init(tmp_path, "test")
    export = tmp_path / "scholar.bib"
    export.write_text(BIB)

    result = commands.import_export(con, "main", p, ["google_scholar", str(export)], 2, False, tmp_path)

    assert "2 records imported" in result
    run, = search.runs(con, "main", p)
    assert run["source"] == "google_scholar" and run["retrieved"] == 2
    assert "searched by a person on its website" in "\n".join(manual.limitations(con, "main", p.queries))


def test_going_on_without_the_database(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False,
             queries=[{"source": "arxiv", "query": "abs:softmax"}, {"source": "ieee", "query": "softmax"}])
    con = setup(tmp_path, p)
    monkeypatch.setattr(search, "PAGES", {"arxiv": lambda q, pos: ([{"title": "One", "year": 2024, "source": "arxiv"}], 1, None)})
    monkeypatch.setattr(guide.search, "run_queries", lambda con, cache, study, p, say, failures:
                        failures.append({"source": "ieee", "query": p.queries[-1].query, "kind": "manual", "message": "fallback"})
                        or {"complete_queries": 0, "with_problem": 0})
    monkeypatch.setattr(guide.viewer, "open_url", lambda url: False)
    guide.Guide(con, tmp_path, CFG, ask=lambda prompt: "r", say=lambda s: None).search("main", protocol.require(con, "main"))
    assert [q.source for q in protocol.require(con, "main").queries] == ["arxiv"]
    assert "removed from the search: ieee" in protocol.render(con, "main") + "\n".join(protocol.amendments(con, "main"))


def test_auto_stops_for_the_person_and_goes_on(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "ieee", "query": "softmax"}], known_papers=[])
    con = setup(tmp_path, p)
    obs.init(tmp_path, "test")
    monkeypatch.setattr(guide.viewer, "open_url", lambda url: False)
    monkeypatch.setattr(search, "PAGES", {"ieee": lambda query, pos: (_ for _ in ()).throw(RuntimeError("IEEE: no access (403)"))})
    export = tmp_path / "x.csv"
    export.write_text(CSV)
    said = []

    def ask(prompt):
        if "Press Enter when the files" in prompt:
            return str(export)
        if "How many results" in prompt:
            return "1"
        if "Where to go?" in prompt:
            return "p"
        if "automated search of IEEE Xplore" in prompt:
            return "m"
        assert "Enter to start" in prompt, prompt
        return ""

    guide.run(con, tmp_path, CFG, ask=ask, say=said.append)
    text = "\n".join(said)
    assert "its own database is not searched" in text and "1 records imported" in text and "=== Database" in text, text[-2000:]


def test_proceedings_volumes_count_for_the_total_and_are_left_out(tmp_path):
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "acm", "query": "softmax"}])
    con = setup(tmp_path, p)
    obs.init(tmp_path, "test")
    p = protocol.require(con, "main")
    f = tmp_path / "acm.bib"
    f.write_text(BIB + "@proceedings{v, title = {CF: Proceedings of X}, year = {2024}, abstract = {All the papers.}}\n")
    said = commands.import_export(con, "main", p, ["acm", str(f)], 3, False, tmp_path)
    assert "2 records imported (1 proceedings volumes left out)" in said
    run, = search.runs(con, "main", p)
    assert (run["total"], run["retrieved"]) == (3, 2) and manual.was_manual(run)
    assert not con.execute("SELECT 1 FROM candidates WHERE title LIKE '%Proceedings of X'").fetchone()
    line = "\n".join(protocol.amendments(con, "main"))
    assert "1 entries for whole proceedings volumes" in line and "differ" not in line
    ids = [x["id"] for x in record.read_lines(record.responses_path(tmp_path))]
    assert len(manual.recorded(tmp_path, "acm", ids)) == 2
