"""No service should get to block the machine: shared intervals, 30 s between IEEE/ACM downloads and a pause after a refusal."""
import httpx
import pytest

from litsynth.tools import fetch as fetch_mod
from litsynth.tools import pace
from litsynth.tools.fetch import arxiv as pdf_arxiv
from litsynth.tools.fetch import browser
from litsynth.tools.search import arxiv, publisher


@pytest.fixture
def clock(monkeypatch):
    now, slept = [1000.0], []

    def sleep(s):
        slept.append(round(s))
        now[0] += s

    monkeypatch.setattr(pace.time, "time", lambda: now[0])
    monkeypatch.setattr(pace.time, "sleep", sleep)
    for name in ("PROXY_HOST", "PROXY_USER", "PROXY_PASS"):
        monkeypatch.setenv(name, "proxy.example:3128" if name == "PROXY_HOST" else "x")
    monkeypatch.setattr(fetch_mod, "find_by_title", lambda t: None)
    return now, slept


class Agent:
    def __init__(self, *answers):
        self.answers, self.refs = list(answers), []

    def fetch(self, ref, out):
        self.refs.append(ref)
        return self.answers.pop(0) if self.answers else {"status": "ok", "source": "x", "path": "p"}


@pytest.mark.parametrize("doi,house,seconds", [("10.1109/a", "ieee", 30), ("10.1145/a", "acm", 30), ("10.1016/a", None, 5)])
def test_interval_between_downloads_counts_from_the_end_of_the_previous(tmp_path, clock, doi, house, seconds):
    now, slept = clock
    agent = Agent()
    for _ in range(3):
        assert fetch_mod.fetch({"doi": doi}, tmp_path, agent, ("ieee", "acm"))["status"] == "ok"
        now[0] += 2
    assert slept == [seconds - 2, seconds - 2]
    assert all(bool(r.get("careful")) == bool(house) for r in agent.refs)


@pytest.mark.parametrize("doi,denied,pauses", [("10.1109/a", 403, True), ("10.1145/a", 429, True), ("10.1016/a", 403, False),
                                              ("10.1016/a", "captcha", True)])
def test_a_refusal_pauses_the_publisher(tmp_path, clock, doi, denied, pauses):
    now, _ = clock
    agent = Agent({"status": "pending", "source": "browser", "error": "refused", "denied": denied})
    fetch_mod.fetch({"doi": doi}, tmp_path, agent, ("ieee", "acm"))
    res = fetch_mod.fetch({"doi": doi}, tmp_path, agent, ("ieee", "acm"))
    assert res["error"].startswith(pace.PAUSED) if pauses else res["status"] == "ok"
    assert len(agent.refs) == (1 if pauses else 2)
    now[0] += fetch_mod.PAUSE + 1
    assert fetch_mod.fetch({"doi": doi}, tmp_path, agent, ("ieee", "acm"))["status"] == "ok"


def test_denial_is_read_from_the_visit():
    assert browser.denial({"goto_status": 403}) == 403
    assert browser.denial({"goto_status": 200, "trace": [{"status": 200}, {"status": 429}]}) == 429
    assert browser.denial({"goto_status": 200, "trace": [{"status": 404}]}) is None


def test_arxiv_pdf_refusal_stops_every_arxiv_request(tmp_path, clock, monkeypatch):
    asked = []

    def http(source, method, url, **kw):
        asked.append(url)
        return httpx.Response(429, request=httpx.Request(method, url))

    monkeypatch.setattr(pdf_arxiv, "http", http)
    monkeypatch.setattr(arxiv, "http", http)
    assert pdf_arxiv.fetch_arxiv("2401.00001", tmp_path)["error"].startswith(pace.PAUSED)
    assert pdf_arxiv.fetch_arxiv("2401.00002", tmp_path)["error"].startswith(pace.PAUSED)
    assert arxiv.get("https://export.arxiv.org/api/query", {}).status_code == 429
    assert len(asked) == 1


def test_a_refused_search_page_is_not_asked_again(clock, monkeypatch):
    asked = []
    monkeypatch.setattr(publisher, "http", lambda s, m, url, **kw: asked.append(url) or httpx.Response(403, request=httpx.Request(m, url)))
    for _ in range(2):
        with pytest.raises(RuntimeError, match="no access"):
            publisher.page("acm", "systems")
    assert len(asked) == 1
