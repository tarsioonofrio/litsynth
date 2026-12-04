"""Estimate of Claude quota by scope."""
import json

from litsynth import backends, obs, record
from litsynth.db import connect
from litsynth.study import estimate, protocol, screen, search

MODELS = {"A": "claude:haiku", "B": "claude:haiku", "C": "claude:sonnet"}


def _study(tmp_path, monkeypatch, n=400):
    obs.init(tmp_path, "teste")
    con = connect(tmp_path / "litsynth.db")
    p = protocol.Protocol(methods=["review"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"],
                          queries=[{"source": "arxiv", "query": "abs:a"}], quality=["q1"], extraction=["f1", "f2"])
    rows = [{"id": i, "year": 2025} for i in range(1, n + 1)]
    monkeypatch.setattr(screen, "records", lambda *a: rows)
    return con, p


def test_more_studies_cost_more(tmp_path, monkeypatch):
    con, p = _study(tmp_path, monkeypatch)
    size = dict(estimate.SIZES)
    n, need = estimate.remaining(con, "main", p, 50, size)
    assert n == 50 and need["quality"]["A"] == 50 * size["quality"] == need["quality"]["B"] and "priority" in need
    total, everything = estimate.remaining(con, "main", p, None, size)
    assert total == round(400 * estimate.TITLE_RATE * estimate.FULL_RATE) and "priority" not in everything
    assert everything["fulltext"]["A"] > need["fulltext"]["A"] and everything["title"] == need["title"]
    caps = [(estimate.CAPACITY, False)] * 2
    low, high, chars = estimate.usage(need, MODELS, caps)["claude"]
    assert low < high and chars > 0  # the Haiku range and the capacity one
    got = estimate.usage(need, {"A": "opencode:opencode-go/deepseek-v4.1-flash", "B": "codex:gpt-6-luna@high", "C": "codex:outro"}, caps)
    assert got["opencode"][0] < got["opencode"][1] and got["codex"][:2] == (None, None)  # a model without measurement contaminates the provider
    low, high, chars = estimate.usage(need, {"B": "codex:gpt-6-luna"}, caps)["codex"]
    assert low == 0 and high == chars / 61_000_000


def test_percentage_of_the_window():
    assert estimate.share(0.04, 0.07) == "4% to 7%" and estimate.share(0, 0.003) == "up to <1%"
    assert estimate.share(None, None) == "not measured" and estimate.share(1.5, 3) == "150% to 300% (1.5 to 3.0 windows)"


def test_report_by_scope(tmp_path, monkeypatch):
    con, p = _study(tmp_path, monkeypatch)
    monkeypatch.setattr(backends, "codex_usage", lambda *a: (0.06, 2_000_000_000.0))
    text = "\n".join(estimate.report(con, tmp_path, "main", p, MODELS | {"B": "codex:gpt-6-luna"}, [40, 9999]))
    assert "5 h window" in text and " 40 |" in text and "all (~128)" in text and "9999" not in text
    assert "Claude" in text and "Codex" in text and "up to" in text and "Already used of the current window: Codex 6%" in text
    assert "week" not in text and "Haiku" in text
    stage = "\n".join(estimate.stage(con, tmp_path, "main", p, MODELS | {"B": "codex:gpt-6-luna"}, "review"))
    assert "How much of the 5 h window" in stage and "already used 6%" in stage and "current window" in stage


def test_learns_capacity_from_usage(tmp_path):
    obs.init(tmp_path, "teste")
    assert estimate.capacity() == [(estimate.CAPACITY, False)] * 2
    for used in (0.1, 0.2, 0.5):
        obs.event("llm_backend", provider="claude", model="sonnet", prompt_chars=1_000_000, used=used, resets=99, week=0.3)
    (low, high), learned = estimate.capacity()[0]
    assert learned and low == high == 5_000_000  # 2 million after the first reading, up to 40% of the window


def test_sizes_measured_in_the_project(tmp_path):
    obs.init(tmp_path, "teste")
    path = record.calls_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {"messages": [{"role": "system", "content": screen.FULL_SYS + " x"}, {"role": "user", "content": "a" * 10_000}]}
    title = {"messages": [{"role": "system", "content": screen.TITLE_SYS}, {"role": "user", "content": "a"}]}
    path.write_text("".join(json.dumps(r) + "\n" for r in [line] * 5 + [title] * 5))
    size, measured = estimate.sizes(tmp_path)
    assert measured == ["fulltext"] and 10_000 < size["fulltext"] < 11_000
