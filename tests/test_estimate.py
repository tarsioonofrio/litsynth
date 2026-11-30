"""Estimativa da cota do Claude por escopo."""
import json

from lit_review import obs, record
from lit_review.db import connect
from lit_review.study import estimate, protocol, screen, search

MODELS = {"A": "claude:haiku", "B": "claude:haiku", "C": "claude:sonnet"}


def _study(tmp_path, monkeypatch, n=400):
    obs.init(tmp_path, "teste")
    con = connect(tmp_path / "lit-review.db")
    p = protocol.Protocol(methods=["slr"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"],
                          queries=[{"source": "arxiv", "query": "abs:a"}], quality=["q1"], extraction=["f1", "f2"])
    rows = [{"id": i, "year": 2025} for i in range(1, n + 1)]
    monkeypatch.setattr(screen, "records", lambda *a: rows)
    return con, p


def test_mais_estudos_custam_mais(tmp_path, monkeypatch):
    con, p = _study(tmp_path, monkeypatch)
    size = dict(estimate.SIZES)
    n, need = estimate.remaining(con, "main", p, 50, size)
    assert n == 50 and need["quality"]["A"] == 50 * size["quality"] == need["quality"]["B"] and "priority" in need
    total, everything = estimate.remaining(con, "main", p, None, size)
    assert total == round(400 * estimate.TITLE_RATE * estimate.FULL_RATE) and "priority" not in everything
    assert everything["fulltext"]["A"] > need["fulltext"]["A"] and everything["title"] == need["title"]
    assert estimate._quota_chars(need, MODELS)[0] < estimate._quota_chars(need, MODELS)[1]  # a faixa do Haiku
    low, high, other = estimate._quota_chars(need, MODELS | {"A": "opencode:x", "B": "codex:y"})
    assert low == high and other > 0


def test_relatorio_por_escopo_e_sem_claude(tmp_path, monkeypatch):
    con, p = _study(tmp_path, monkeypatch)
    text = "\n".join(estimate.report(con, tmp_path, "main", p, MODELS, [40, 9999]))
    assert " 40 |" in text and "todos (~128)" in text and "9999" not in text and "Haiku" in text and "medida uma única vez" in text
    assert "nenhum papel" in estimate.report(con, tmp_path, "main", p, {"A": "codex:x"})[0]


def test_aprende_a_capacidade_com_o_uso(tmp_path):
    obs.init(tmp_path, "teste")
    assert estimate.capacity() == [(estimate.CAPACITY, False)] * 2
    for used in (0.1, 0.2, 0.5):
        obs.event("llm_backend", provider="claude", model="sonnet", prompt_chars=1_000_000, used=used, resets=99, week=0.3)
    (low, high), learned = estimate.capacity()[0]
    assert learned and low == high == 5_000_000  # 2 milhões depois da primeira leitura, para 40% da janela


def test_tamanhos_medidos_no_projeto(tmp_path):
    obs.init(tmp_path, "teste")
    path = record.calls_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {"messages": [{"role": "system", "content": screen.FULL_SYS + " x"}, {"role": "user", "content": "a" * 10_000}]}
    title = {"messages": [{"role": "system", "content": screen.TITLE_SYS}, {"role": "user", "content": "a"}]}
    path.write_text("".join(json.dumps(r) + "\n" for r in [line] * 5 + [title] * 5))
    size, measured = estimate.sizes(tmp_path)
    assert measured == ["fulltext"] and 10_000 < size["fulltext"] < 11_000
