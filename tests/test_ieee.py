"""IEEE Xplore through its API when there is a key; by hand otherwise."""
import zipfile

import httpx
import pytest

from litsynth import obs, record
from litsynth.study import flow, guide, manual, package, prisma, protocol, recovery, replay, search
from litsynth.tools.search import common, ieee

from test_guide import CFG
from test_methods import make, setup


@pytest.fixture(autouse=True)
def _nothing_in_the_open_databases(monkeypatch):
    monkeypatch.setattr(search, "_publisher_elsewhere", lambda *a, **k: ([], 0, None))

KEY = "k3y-that-must-not-appear"


def _api(monkeypatch, answer):
    asked = []

    def request(method, url, params=None, **kw):
        asked.append(params)
        status, headers, body = answer(params)
        return httpx.Response(status, headers=headers, json=body, request=httpx.Request(method, url, params=params))

    monkeypatch.setattr(httpx, "request", request)
    monkeypatch.setattr(ieee, "throttle", lambda *a: None)
    monkeypatch.setenv("IEEE_API_KEY", KEY)
    return asked


def _study(tmp_path):
    con = setup(tmp_path, make(methods=["mapping"], human_check=False, queries=[{"source": "ieee", "query": "softmax"}]))
    obs.init(tmp_path, "test")
    obs.register_secrets({"IEEE_API_KEY": KEY})
    return con, protocol.require(con, "main")


@pytest.mark.parametrize("field", ["total_records", "totalfound"])
def test_pages_start_at_one_and_the_run_is_declared_packaged_and_replayed(tmp_path, monkeypatch, field):
    def answer(params):
        n = params["start_record"]
        article = {"title": f"Softmax {n}", "doi": f"10.1109/{n}", "publication_year": "2024", "publication_title": "T",
                   "abstract": "an abstract only IEEE sent", "authors": {"authors": [{"full_name": "Ana Silva"}]}}
        return 200, {}, {field: 2, "articles": [article]}

    asked = _api(monkeypatch, answer)
    con, p = _study(tmp_path)
    assert not manual.by_hand("ieee") and not manual.by_hand("acm")
    assert search.run_queries(con, tmp_path / "cache", "main", p, lambda s: None)["complete_queries"] == 1
    assert [a["start_record"] for a in asked] == [1, 2]
    run, = search.runs(con, "main", p)
    assert run["retrieved"] == 2 and not manual.was_manual(run)
    assert "Metadata API" in "\n".join(protocol.amendments(con, "main"))
    text = prisma.build(con, tmp_path, "main", p, flow.numbers(con, "main", p)).read_text()
    assert "IEEE Xplore Metadata API" in text and "searched by hand" not in text
    found, rep = replay.Results(), record.Replay(tmp_path)
    (tmp_path / "replay").mkdir()
    with record.replaying(rep):
        replay._search(replay.Source(con, tmp_path, tmp_path, None), "main", rep, tmp_path / "replay", found)
    assert [(stage, state) for stage, state, _, _ in found.rows] == [("search", replay.SAME)], found.rows
    assert all(KEY not in f.read_text(errors="ignore") for f in (tmp_path / "record").rglob("*.jsonl"))
    common.http  # the responses are recorded in the project, but stay out of the package
    record.response("openalex", "GET", "u", None, None, httpx.Response(200, content=b"kept"))
    path = package.build(con, tmp_path, "main", say=lambda s: None)
    with zipfile.ZipFile(path) as z:
        index = z.read("record/responses.jsonl").decode()
        assert '"openalex"' in index and '"ieee"' not in index
        assert len([n for n in z.namelist() if n.startswith("record/http/")]) == 1
        assert "left out" in z.read("manifest.json").decode()


def test_inactive_key_offers_the_search_by_hand(tmp_path, monkeypatch):
    _api(monkeypatch, lambda params: (403, {"x-mashery-error-code": "ERR_403_DEVELOPER_INACTIVE",
                                            "x-error-detail-header": "Account Inactive"}, {}))
    con, p = _study(tmp_path)
    failures, said = [], []
    search.run_queries(con, tmp_path / "cache", "main", p, said.append, failures)
    assert failures[0]["kind"] == "auth" and "IEEE activates" in failures[0]["message"]
    assert KEY not in "\n".join(said) + failures[0]["message"]
    export = tmp_path / "x.csv"
    export.write_text('"Document Title","Publication Year"\n"By hand","2024"\n')
    monkeypatch.setattr(guide.viewer, "open_url", lambda url: False)
    answers = iter(["m", str(export), "1"])
    guide.Guide(con, tmp_path, CFG, ask=lambda prompt: next(answers), say=said.append).search("main", p)
    run, = search.runs(con, "main", p)
    assert manual.was_manual(run) and run["retrieved"] == 1
    for status, code, kind in ((403, "ERR_403_DEVELOPER_OVER_RATE", "quota"), (503, "", "network")):
        _api(monkeypatch, lambda params: (status, {"x-mashery-error-code": code}, {}))
        with pytest.raises((RuntimeError, httpx.HTTPError)) as e:
            ieee.page("x")
        assert recovery.classify(e.value) == kind and KEY not in str(e.value)


def test_auto_offers_ieee_export_after_two_html_pages(tmp_path, monkeypatch):
    monkeypatch.delenv("IEEE_API_KEY", raising=False)
    con, p = _study(tmp_path)
    monkeypatch.setattr(guide.manual, "via", lambda source, auto=(): "html_scrape")  # the person asked for the automatic way
    monkeypatch.setattr(search, "PAGES", {})
    monkeypatch.setattr(guide.estimate, "stage", lambda *args, **kwargs: [])
    monkeypatch.setattr(guide.viewer, "open_url", lambda url: False)
    export = tmp_path / "ieee.csv"
    export.write_text('"Document Title","Publication Year","DOI"\n"Exported paper","2024","10.1109/3"\n')
    answers = iter(["x", str(export), "1"])
    said, asked = [], []
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: (asked.append(prompt), next(answers))[1], say=said.append)
    g.count = lambda protocol: (51, [(protocol.queries[0], "51")])

    g.gate("main", p, "search", None)
    assert con.execute("SELECT 1 FROM meta WHERE key=?", (guide._ieee_export_key("main", p.queries[0]),)).fetchone()
    g.search("main", p)

    run, = search.runs(con, "main", p)
    assert manual.was_manual(run) and run["retrieved"] == 1
    assert not con.execute("SELECT 1 FROM meta WHERE key=?", (guide._ieee_export_key("main", p.queries[0]),)).fetchone()
    assert "at least 51 results" in "\n".join(asked)


def test_an_unexpected_answer_is_not_read_as_empty(tmp_path, monkeypatch):
    _api(monkeypatch, lambda params: (200, {}, {"total_records": 3, "records": []}))
    obs.init(tmp_path, "test")
    with pytest.raises(RuntimeError, match="unexpected answer"):
        ieee.page("x")
    monkeypatch.delenv("IEEE_API_KEY")
    assert not manual.by_hand("ieee")
