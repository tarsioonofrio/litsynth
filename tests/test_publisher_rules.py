"""IEEE and ACM (user decision, 05/12/2026): open databases and open copies first; the websites only by hand unless asked."""
import csv

import httpx
import pytest

from litsynth import record
from litsynth.study import commands, guide, manual, protocol, replay, search
from litsynth.tools import fetch as fetch_mod
from litsynth.tools.fetch import openaccess
from litsynth.tools.search import ieee, publisher

from test_guide import CFG
from test_methods import make, setup
from test_publisher import _proxy

LOCATIONS = openaccess.locations  # the real one (the tests of the program replace it)
OPEN = {"title": "Open work", "doi": "10.1109/o", "year": 2024, "source": "openalex", "abstract": "from the open base", "authors": ""}
OWN = {"title": "Open work", "doi": "10.1109/o", "year": 2024, "source": "ieee", "abstract": "from the publisher", "authors": ""}


def study(tmp_path, source="ieee", **kw):
    con = setup(tmp_path, make(methods=["mapping"], human_check=False, queries=[{"source": source, "query": "softmax"}], **kw))
    return con, protocol.require(con, "main")


def open_bases(monkeypatch, order):
    monkeypatch.setattr(search, "_publisher_elsewhere", lambda *a, **k: (order.append("open"), ([OPEN], 1, None))[1])


def test_with_a_key_the_open_databases_come_first_and_the_api_completes(tmp_path, monkeypatch):
    monkeypatch.setenv("IEEE_API_KEY", "k")
    order = []
    open_bases(monkeypatch, order)
    monkeypatch.setattr(ieee, "page", lambda query, start: (order.append("api"), ([OWN], 1))[1])
    con, p = study(tmp_path)
    assert search.run_queries(con, tmp_path / "cache", "main", p, lambda s: None)["complete_queries"] == 1
    run, = search.runs(con, "main", p)
    assert order == ["open", "api"] and manual.method(run) == "api" and (run["total"], run["retrieved"]) == (2, 2)
    assert con.execute("SELECT abstract FROM candidates WHERE doi='10.1109/o'").fetchone()[0] == "from the open base"
    lines = manual.limitations(con, "main", p.queries)
    assert "Before its own search" in lines[0] and "Metadata API" in lines[1]


def test_with_a_proxy_the_website_waits_for_the_person_unless_asked(tmp_path, monkeypatch):
    _proxy(monkeypatch)

    def never(*a, **k):
        raise AssertionError("the website must not be read")

    monkeypatch.setattr(publisher, "page", never)
    open_bases(monkeypatch, [])
    con, p = study(tmp_path, "acm")
    failures = []
    search.run_queries(con, tmp_path / "cache", "main", p, lambda s: None, failures)
    assert failures[0]["kind"] == "manual"
    monkeypatch.setattr(guide.viewer, "open_url", lambda url: False)
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: "o", say=lambda s: None)  # only the open databases
    assert g.manual_search("main", p, p.queries[0])
    run, = search.runs(con, "main", p)
    assert manual.method(run) == "other_db" and run["retrieved"] == 1


def test_asking_for_the_automatic_way_is_recorded_in_the_protocol(tmp_path, monkeypatch):
    _proxy(monkeypatch)
    con, p = study(tmp_path, "acm")
    monkeypatch.setattr(guide.viewer, "open_url", lambda url: False)
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: "a", say=lambda s: None)
    assert not g.manual_search("main", p, p.queries[0])  # the plan changed: the search runs again
    assert protocol.require(con, "main").publisher_auto == ["acm-metadata"]
    assert "automatic access to publisher websites" in "\n".join(protocol.amendments(con, "main"))


def test_an_import_by_hand_takes_the_open_databases_too_and_replays(tmp_path, monkeypatch):
    open_bases(monkeypatch, [])
    con, p = study(tmp_path)
    export = tmp_path / "x.csv"
    export.write_text('"Document Title","Publication Year","DOI"\n"Exported paper","2024","10.1109/3"\n')
    from litsynth import obs
    obs.init(tmp_path, "test")
    assert "1 records imported, 2 new" in commands.import_export(con, "main", p, ["ieee", str(export)], 1, False, tmp_path / "cache")
    run, = search.runs(con, "main", p)
    assert manual.was_manual(run) and (run["total"], run["retrieved"]) == (2, 2)
    found, rep = replay.Results(), record.Replay(tmp_path)
    (tmp_path / "replay").mkdir()
    with record.replaying(rep):
        replay._search(replay.Source(con, tmp_path, tmp_path, None), "main", rep, tmp_path / "replay", found)
    assert [(stage, state) for stage, state, _, _ in found.rows] == [("search", replay.SAME)], found.rows


def test_an_open_copy_comes_before_the_publisher(tmp_path, monkeypatch):
    _proxy(monkeypatch)

    class Agent:
        def fetch(self, ref, out):
            raise AssertionError("the publisher must not be visited when there is an open copy")

    monkeypatch.setattr(fetch_mod, "find_by_title", lambda t: None)
    monkeypatch.setattr(fetch_mod, "fetch_open", lambda doi, out: {"status": "ok", "source": "open-access", "path": "p"})
    got = fetch_mod.fetch({"doi": "10.1145/c", "title": "t"}, tmp_path, Agent(), ("acm",))
    assert got["source"] == "open-access"


def test_open_copies_never_lead_to_the_publisher_or_inside_the_network(tmp_path, monkeypatch):
    for bad in ("https://dl.acm.org/doi/pdf/x", "https://ieeexplore.ieee.org/x.pdf", "https://doi.org/10.1109/x",
                "http://127.0.0.1/x.pdf", "http://10.0.0.1/x.pdf", "file:///etc/passwd", "http://localhost/x"):
        assert not openaccess.allowed(bad), bad
    asked = []

    def http(source, method, url, **kw):
        asked.append(url)
        return httpx.Response(302, headers={"location": "https://dl.acm.org/doi/pdf/x"}, request=httpx.Request(method, url))

    monkeypatch.setattr(openaccess, "http", http)
    monkeypatch.setattr(openaccess, "locations", lambda doi: [("https://repo.example.edu/x.pdf", "")])
    res = openaccess.fetch_open("10.1145/c", tmp_path)
    assert res["status"] == "pending" and "not followed" in res["error"] and asked == ["https://repo.example.edu/x.pdf"]


def test_locations_come_from_both_indexes(monkeypatch):
    monkeypatch.setattr(openaccess.openalex, "get", lambda params, **kw: {"results": [{"locations": [
        {"is_oa": True, "pdf_url": "https://repo.example.edu/a.pdf", "version": "publishedVersion"},
        {"is_oa": False, "pdf_url": "https://repo.example.edu/closed.pdf"},
        {"is_oa": True, "pdf_url": "https://dl.acm.org/doi/pdf/x"}]}]})
    monkeypatch.setattr(openaccess.semanticscholar, "_request", lambda *a, **k: httpx.Response(
        200, json={"openAccessPdf": {"url": "https://other.example.org/b.pdf"}}))
    assert LOCATIONS("10.1145/c") == [("https://repo.example.edu/a.pdf", "publishedVersion"), ("https://other.example.org/b.pdf", "")]


def test_missing_pdfs_open_by_hand_and_automatic_only_when_asked(tmp_path, monkeypatch):
    _proxy(monkeypatch)
    con, p = study(tmp_path, "acm")
    listed = tmp_path / "missing_pdfs.csv"
    with listed.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "file in inbox/", "title", "doi", "link", "error"])
        w.writerow([1, "1.pdf", "t", "10.1145/c", "https://doi.org/10.1145/c", ""])
    opened, answers = [], iter(["o", "a"])
    monkeypatch.setattr(guide.viewer, "open_url", lambda url: opened.append(url) or True)
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: next(answers), say=lambda s: None)
    assert g.missing_pdfs("main", p, {"missing": 1, "list": str(listed), "publisher_missing": {"acm": 1}})
    assert opened == ["https://doi.org/10.1145/c"] and protocol.require(con, "main").publisher_auto == ["acm-pdf"]


@pytest.mark.parametrize("key,previous,want", [(True, False, True), (False, False, False), (True, True, False)])
def test_a_key_puts_ieee_in_new_plans_only(tmp_path, monkeypatch, key, previous, want):
    if key:
        monkeypatch.setenv("IEEE_API_KEY", "k")
    asked = []

    def advisor(model, system, user, schema, **kw):
        asked.append(user)
        return make(methods=["mapping"], queries=[{"source": "ieee", "query": "softmax"}, {"source": "openalex", "query": "softmax"}],
                    publisher_auto=["ieee-pdf"])  # the Advisor cannot turn this on

    monkeypatch.setattr(protocol, "chat_model", advisor)
    before = make(methods=["mapping"], queries=[{"source": "openalex", "query": "softmax"}]) if previous else None
    path = protocol.propose(tmp_path, "main", None, "map softmax units", "m", previous=before)
    made = protocol.stored(path.read_text())
    assert ("ieee" in {q.source for q in made.queries}) == want and made.publisher_auto == []
