"""arXiv: interval between processes, retry when it blocks and contact in the User-Agent."""
import httpx
import pytest

from litsynth.study import recovery
from litsynth.tools.search import arxiv

FEED = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'


def resp(status, headers=None):
    return httpx.Response(status, text=FEED, headers=headers or {}, request=httpx.Request("GET", "https://export.arxiv.org/api/query"))


@pytest.fixture(autouse=True)
def quiet(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(arxiv, "wait_turn", lambda interval=3.0: None)
    sleeps = []
    monkeypatch.setattr(arxiv.time, "sleep", sleeps.append)
    return sleeps


def test_contact_goes_in_the_user_agent(monkeypatch):
    monkeypatch.delenv("ARXIV_CONTACT", raising=False)
    assert arxiv.headers() == {"User-Agent": "litsynth/0.1"}
    monkeypatch.setenv("ARXIV_CONTACT", "alguem@exemplo.org")
    assert arxiv.headers()["User-Agent"] == "litsynth/0.1 (mailto:alguem@exemplo.org)"
    monkeypatch.setenv("ARXIV_CONTACT", "https://exemplo.org/contato")
    assert arxiv.headers()["User-Agent"] == "litsynth/0.1 (https://exemplo.org/contato)"


def test_retries_when_blocked_and_honors_retry_after(monkeypatch, quiet):
    answers = iter([resp(403), resp(429, {"retry-after": "7"}), resp(200)])
    monkeypatch.setattr(arxiv, "http", lambda *a, **k: next(answers))
    assert arxiv.get("https://x", {}).status_code == 200
    assert quiet == [30, 7]


def test_gives_up_after_the_attempts(monkeypatch, quiet):
    calls = []
    monkeypatch.setattr(arxiv, "http", lambda *a, **k: calls.append(1) or resp(403))
    assert arxiv.get("https://x", {}).status_code == 403
    assert len(calls) == len(arxiv.WAITS) + 1 and quiet == list(arxiv.WAITS)


def test_interval_applies_between_processes(tmp_path, monkeypatch, quiet):
    monkeypatch.undo()  # restores the real wait_turn
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c2"))
    slept = []
    monkeypatch.setattr(arxiv.time, "sleep", slept.append)
    arxiv.wait_turn()
    arxiv.wait_turn()  # the second one sees the time written by the first
    assert not slept[:0] and len(slept) == 1 and 0 < slept[0] <= arxiv.INTERVAL


def test_arxiv_403_is_not_a_key_failure():
    req = httpx.Request("GET", "https://export.arxiv.org/api/query")
    err = httpx.HTTPStatusError("403", request=req, response=httpx.Response(403, request=req))
    assert recovery.classify(err) == "network"
    other = httpx.Request("GET", "https://api.elsevier.com/x")
    assert recovery.classify(httpx.HTTPStatusError("403", request=other, response=httpx.Response(403, request=other))) == "auth"
