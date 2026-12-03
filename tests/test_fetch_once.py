"""Download dos PDFs: o que falhou não é tentado de novo, a editora que só falha fica de lado e os que faltam vão para uma lista."""
import types

import pytest

from litsynth import inbox
from litsynth.db import connect
from litsynth.study import commands, protocol, screen, select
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
    p = types.SimpleNamespace(criteria_hash=lambda: "c")
    final = {r["id"]: {"final": {"decision": "include"}} for r in rows}
    monkeypatch.setattr(screen, "decisions", lambda *a, **k: final)
    monkeypatch.setattr(screen, "eligible", lambda *a, **k: rows)
    monkeypatch.setattr(select, "deferred", lambda *a, **k: set())
    monkeypatch.setattr(inbox, "import_inbox", lambda *a, **k: "ok")
    monkeypatch.setattr(browser, "BrowserAgent", lambda *a, **k: object())
    calls = []

    def fake(ref, out, agent=None):
        calls.append(ref["doi"])
        return {"status": "ok", "path": "p", "source": "x"} if ref["doi"].startswith("10.1109") else {"status": "pending", "source": "none", "error": "bloqueado"}

    monkeypatch.setattr(fetch_mod, "fetch", fake)
    return tmp_path, con, p, calls


def test_falha_nao_e_repetida_e_editora_que_so_falha_fica_de_lado(world):
    root, con, p, calls = world
    cfg = {"browser": {"max_steps": 1, "min_interval_s": 0}}
    (root / "outputs" / "main").mkdir(parents=True)
    res = commands.fetch_included(con, root, cfg, "main", p, lambda s: None)
    # 5 falhas seguidas da 10.1016 fecham a editora: os outros 2 não são tentados; o da outra editora baixa
    assert calls.count("10.1109/y.8") == 1 and sum(c.startswith("10.1016") for c in calls) == commands.SKIP_AFTER
    assert res["baixados_agora"] == 1 and res["faltam"] == 7 and res["incluidos_no_titulo"] == 8
    skipped = con.execute("SELECT error FROM pdfs WHERE error LIKE 'pulado%'").fetchall()
    assert len(skipped) == 2
    lista = (root / "outputs" / "main" / "pdfs_faltando.csv").read_text()
    assert "Paper 1" in lista and "https://doi.org/10.1016/x.1" in lista and "1.pdf" in lista and "Paper 8" not in lista
    # segunda passada: nada novo para tentar
    calls.clear()
    again = commands.fetch_included(con, root, cfg, "main", p, lambda s: None)
    assert calls == [] and again["faltam"] == 7
    # --force repete os que falharam
    commands.fetch_included(con, root, cfg, "main", p, lambda s: None, retry=True)
    assert len(calls) == commands.SKIP_AFTER
