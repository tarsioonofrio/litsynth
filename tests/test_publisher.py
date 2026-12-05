"""Publisher HTML collection is page-based, observable, and stops when access is denied."""
import json

import httpx
import pytest

from litsynth.study import flow, manual, prisma, protocol, search
from litsynth.tools.search import publisher
from test_methods import make, setup


def test_parse_jsonld_and_html_cards():
    html = f'''<script type="application/ld+json">{json.dumps({"numberOfItems": 1, "itemListElement": [{"@type": "ScholarlyArticle", "name": "A paper about systems", "identifier": "10.1234/test", "datePublished": "2024", "author": [{"name": "Ada Lovelace"}], "abstract": "An abstract."}]})}</script>'''
    items, total = publisher.parse(html, "acm")
    assert total == 1
    assert (items[0]["title"], items[0]["doi"], items[0]["year"], items[0]["authors"]) == (
        "A paper about systems", "10.1234/test", 2024, "Ada Lovelace")

    html = '''<div class="result-item"><a href="/doi/10.5555/paper">A second paper about systems</a>
      <span class="year">2023</span><span class="authors">Grace Hopper</span>
      <div class="abstract">A useful abstract.</div><a href="/doi/10.5555/citation">Citation</a></div><p>2 results</p>'''
    items, total = publisher.parse(html, "acm")
    assert total == 2 and items[0]["title"] == "A second paper about systems"
    assert items[0]["doi"] == "10.5555/paper"
    assert items[0]["authors"] == "Grace Hopper" and items[0]["abstract"] == "A useful abstract."


def test_page_builds_publisher_urls_and_returns_next_position(monkeypatch):
    asked = []
    throttles = []

    def http(source, method, url, **kwargs):
        asked.append((source, url))
        body = '<script type="application/ld+json">' + json.dumps({"totalResults": 51, "itemListElement": [
            {"@type": "ScholarlyArticle", "name": "A paper about systems", "identifier": "10.1234/test"}
        ]}) + '</script>'
        return httpx.Response(200, text=body, request=httpx.Request(method, url))

    monkeypatch.setattr(publisher, "http", http)
    monkeypatch.setattr(publisher, "throttle", lambda *args: throttles.append(args))
    items, total, nxt = publisher.page("acm", "systems", 0, 2020, 2025)
    assert total == 51 and len(items) == 1 and nxt == 1
    assert "startPage=0" in asked[0][1] and "pageSize=50" in asked[0][1]
    assert "AfterYear=2020" in asked[0][1] and "BeforeYear=2025" in asked[0][1]
    publisher.page("ieee", "systems")
    assert throttles == [("publisher-acm", 30.0), ("publisher-ieee", 120.0)]


def test_denial_is_not_retried_or_bypassed(monkeypatch):
    asked = []

    def http(source, method, url, **kwargs):
        asked.append(url)
        return httpx.Response(403, text="Access denied", request=httpx.Request(method, url))

    monkeypatch.setattr(publisher, "http", http)
    monkeypatch.setattr(publisher, "throttle", lambda *args: None)
    with pytest.raises(RuntimeError, match="no bypass attempted"):
        publisher.page("ieee", "systems")
    assert len(asked) == 1


def test_acm_search_runs_through_study_and_is_declared(tmp_path, monkeypatch):
    _proxy(monkeypatch)
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "acm", "query": "systems"}],
             publisher_auto=["acm-metadata"])
    con = setup(tmp_path, p)
    monkeypatch.setattr(search, "_publisher_elsewhere", lambda *a, **k: ([{"title": "Open work", "doi": "10.1145/o", "year": 2024,
                                                                           "source": "openalex", "abstract": "x"}], 1, None))
    monkeypatch.setattr(publisher, "page", lambda source, query, pos: ([{"title": "A paper about systems", "doi": "10.1234/a",
                                                                         "year": 2024, "authors": "Ada Lovelace", "source": "acm",
                                                                         "abstract": "An abstract."}], 1, None))
    result = search.run_queries(con, tmp_path / "cache", "main", protocol.require(con, "main"), lambda _: None)
    assert result["complete_queries"] == 1
    run, = search.runs(con, "main", protocol.require(con, "main"))
    assert manual.method(run) == "html_scrape" and not manual.was_manual(run)
    limitations = manual.limitations(con, "main", protocol.require(con, "main").queries)
    assert "Before its own search" in limitations[0] and "HTML search pages" in limitations[1] and "; 1 records)" in limitations[1]
    assert (run["total"], run["retrieved"]) == (2, 2)
    text = prisma.build(con, tmp_path, "main", protocol.require(con, "main"), flow.numbers(con, "main", protocol.require(con, "main"))).read_text()
    assert "ACM Digital Library, search results collected automatically" in text


def _proxy(monkeypatch):
    for name in ("PROXY_HOST", "PROXY_USER", "PROXY_PASS"):
        monkeypatch.setenv(name, "proxy.example:3128" if name == "PROXY_HOST" else "x")


@pytest.mark.parametrize("source,key,proxied,auto,how", [
    ("ieee", True, True, (), "api"), ("ieee", True, False, (), "api"), ("ieee", False, True, (), "manual"),
    ("ieee", False, True, ("ieee-metadata",), "html_scrape"), ("ieee", False, True, ("ieee-pdf", "acm-metadata"), "manual"),
    ("ieee", False, False, ("ieee-metadata",), "other_db"), ("acm", True, True, (), "manual"),
    ("acm", False, True, ("acm-metadata",), "html_scrape"), ("acm", True, False, (), "other_db")])
def test_how_a_publisher_is_searched(monkeypatch, source, key, proxied, auto, how):
    if key:
        monkeypatch.setenv("IEEE_API_KEY", "k")
    if proxied:
        _proxy(monkeypatch)
    assert manual.via(source, auto) == how


def test_without_proxy_the_publisher_is_looked_for_in_other_databases(tmp_path, monkeypatch):
    for name in ("PROXY_HOST", "PROXY_USER", "PROXY_PASS", "IEEE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    asked = []

    def openalex_get(params):
        asked.append(("openalex", params["filter"].split("doi_starts_with:")[1], params["cursor"]))
        first = params["cursor"] == "*" and "10.1109" in params["filter"]
        n = len(asked)
        work = {"title": f"Work {n}", "doi": f"https://doi.org/10.1109/{n}", "publication_year": 2024}
        return {"results": [work], "meta": {"count": 2 if first else 1, "next_cursor": "c2" if first else None}}

    def scopus_page(query, pos):
        asked.append(("scopus", query, pos))
        return [{"title": f"Scopus {len(asked)}", "doi": f"10.1109/s{len(asked)}", "year": 2024, "source": "scopus"}], 1, None

    def never(*a, **k):
        raise AssertionError("the publisher website must not be read without a proxy")

    monkeypatch.setattr(search, "_openalex_get", openalex_get)
    monkeypatch.setattr(search, "_scopus", scopus_page)
    monkeypatch.setattr(publisher, "page", never)
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "ieee", "query": "systems"}])
    con = setup(tmp_path, p)
    p = protocol.require(con, "main")
    assert search.run_queries(con, tmp_path / "cache", "main", p, lambda _: None)["complete_queries"] == 1
    run, = search.runs(con, "main", p)
    assert manual.method(run) == "other_db" and (run["total"], run["retrieved"]) == (5, 5)
    assert [a[:2] for a in asked] == [("openalex", "10.1109"), ("openalex", "10.23919"),
                                      ("scopus", "TITLE-ABS-KEY(systems) AND DOI(10.1109*)"),
                                      ("scopus", "TITLE-ABS-KEY(systems) AND DOI(10.23919*)"), ("openalex", "10.1109")]
    assert "was not searched" in manual.limitations(con, "main", p.queries)[0]
    text = prisma.build(con, tmp_path, "main", p, flow.numbers(con, "main", p)).read_text()
    assert "IEEE Xplore not searched" in text and "OpenAlex and Scopus" in text
