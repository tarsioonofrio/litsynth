"""PDF download: what failed is not tried again, a publisher that only fails is set aside and the missing ones go to a list."""
import types

import pytest

from litsynth import inbox
from litsynth.db import connect
from litsynth.study import commands, screen, select
from litsynth.tools import fetch as fetch_mod
from litsynth.tools.fetch import browser


@pytest.fixture
def world(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    rows = []
    for i in range(1, 9):
        doi = f"10.1016/x.{i}" if i <= 7 else "10.1109/y.8"
        con.execute("INSERT INTO candidates(id,title,year,doi,source) VALUES(?,?,?,?,?)", (i, f"Paper {i}", 2025, doi, "x"))
        rows.append({"id": i, "title": f"Paper {i}", "doi": doi, "arxiv_id": None})
    con.commit()
    p = types.SimpleNamespace(criteria_hash=lambda: "c", queries=[])
    final = {r["id"]: {"final": {"decision": "include"}} for r in rows}
    monkeypatch.setattr(screen, "decisions", lambda *a, **k: final)
    monkeypatch.setattr(screen, "eligible", lambda *a, **k: rows)
    monkeypatch.setattr(select, "deferred", lambda *a, **k: set())
    monkeypatch.setattr(inbox, "import_inbox", lambda *a, **k: "ok")
    monkeypatch.setattr(browser, "BrowserAgent", lambda *a, **k: object())
    calls = []

    def fake(ref, out, agent=None, publishers=()):
        calls.append(ref["doi"])
        return {"status": "ok", "path": "p", "source": "x"} if ref["doi"].startswith("10.1109") else {"status": "pending", "source": "none", "error": "bloqueado"}

    monkeypatch.setattr(fetch_mod, "fetch", fake)
    return tmp_path, con, p, calls


def test_failure_not_repeated_and_failing_publisher_set_aside(world):
    root, con, p, calls = world
    cfg = {"browser": {"max_steps": 1, "min_interval_s": 0}}
    (root / "outputs" / "main").mkdir(parents=True)
    res = commands.fetch_included(con, root, cfg, "main", p, lambda s: None)
    # 5 failures in a row of 10.1016 close the publisher: the other 2 are not tried; the one from the other publisher downloads
    assert calls.count("10.1109/y.8") == 1 and sum(c.startswith("10.1016") for c in calls) == commands.SKIP_AFTER
    assert res["downloaded_now"] == 1 and res["missing"] == 7 and res["included_by_title"] == 8
    skipped = con.execute("SELECT error FROM pdfs WHERE error LIKE 'skipped%'").fetchall()
    assert len(skipped) == 2
    lista = (root / "outputs" / "main" / "missing_pdfs.csv").read_text()
    assert "Paper 1" in lista and "https://doi.org/10.1016/x.1" in lista and "1.pdf" in lista and "Paper 8" not in lista
    # second pass: nothing new to try
    calls.clear()
    again = commands.fetch_included(con, root, cfg, "main", p, lambda s: None)
    assert calls == [] and again["missing"] == 7
    # --force repeats the ones that failed
    commands.fetch_included(con, root, cfg, "main", p, lambda s: None, retry=True)
    assert len(calls) == commands.SKIP_AFTER


def _proxy(monkeypatch):
    for name in ("PROXY_HOST", "PROXY_USER", "PROXY_PASS"):
        monkeypatch.setenv(name, "proxy.example:3128" if name == "PROXY_HOST" else "x")


def test_publisher_websites_only_when_asked_for_as_a_source(tmp_path, monkeypatch):
    monkeypatch.delenv("PROXY_HOST", raising=False)
    assert fetch_mod.fetch({"doi": "10.1109/a"}, tmp_path, None, ("ieee",))["error"].startswith(fetch_mod.NOT_ASKED)
    _proxy(monkeypatch)
    opened = []

    class Agent:
        def fetch(self, ref, out):
            opened.append(ref.get("doi") or ref.get("url"))
            return {"status": "ok", "source": "x", "path": "p"}

    monkeypatch.setattr(fetch_mod, "find_by_title", lambda t: None)
    for ref in ({"doi": "10.1109/a"}, {"doi": "10.23919/b"}, {"doi": "10.1145/c"}, {"url": "https://dl.acm.org/doi/10.1145/d"},
                {"url": "https://ieeexplore.ieee.org/document/1"}):
        res = fetch_mod.fetch(ref | {"title": "t"}, tmp_path, Agent())
        assert res["status"] == "pending" and res["error"].startswith(fetch_mod.NOT_ASKED)
    assert opened == []
    assert fetch_mod.fetch({"doi": "10.1109/a"}, tmp_path, Agent(), ("ieee",))["status"] == "ok"
    assert fetch_mod.fetch({"doi": "10.1145/c"}, tmp_path, Agent(), ("ieee",))["status"] == "pending"
    assert fetch_mod.fetch({"doi": "10.1016/e"}, tmp_path, Agent())["status"] == "ok"
    assert opened == ["10.1109/a", "10.1016/e"]


def test_left_out_publisher_is_tried_once_it_becomes_a_source(world, monkeypatch):
    _proxy(monkeypatch)
    root, con, p, calls = world
    cfg = {"browser": {"max_steps": 1, "min_interval_s": 0}}
    (root / "outputs" / "main").mkdir(parents=True)

    def fake(ref, out, agent=None, publishers=()):
        calls.append(ref["doi"])
        if ref["doi"].startswith("10.1109") and "ieee" in publishers:
            return {"status": "ok", "path": "p", "source": "x"}
        return {"status": "pending", "source": "none", "error": fetch_mod.NOT_ASKED + ": left out"}

    monkeypatch.setattr(fetch_mod, "fetch", fake)
    commands.fetch_included(con, root, cfg, "main", p, lambda s: None)
    assert len(calls) == 8  # being left out does not count as a failure of the publisher
    calls.clear()
    p.queries = [types.SimpleNamespace(source="ieee")]
    assert commands.fetch_included(con, root, cfg, "main", p, lambda s: None)["downloaded_now"] == 1 and calls == ["10.1109/y.8"]
