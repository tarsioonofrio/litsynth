import pytest

from lit_review.agents import synth
from lit_review.db import connect

HITS = [{"title": "A", "year": 2024, "page": 1, "text": "x", "doi": None, "arxiv_id": "1"}]


def _setup(monkeypatch, tmp_path, edits, reviews):
    calls = []

    def chat(model, msgs, **kw):
        calls.append((model, msgs[-1]["content"]))
        return "rascunho [1]" if model == "cand" else edits.pop(0)

    monkeypatch.setattr(synth, "chat", chat)
    monkeypatch.setattr(synth, "chat_model", lambda *a, **k: synth.SynthReview(**reviews.pop(0)))
    monkeypatch.setattr(synth, "search_all", lambda *a: HITS)
    for var, v in (("CANDIDATE_MODEL", "cand"), ("ADVISOR_MODEL", "adv"), ("REVIEWER_MODEL", "rev")):
        monkeypatch.setenv(var, v)
    return connect(tmp_path / "db"), calls


def test_advisor_approves_draft(monkeypatch, tmp_path):
    con, calls = _setup(monkeypatch, tmp_path, [f"DECISAO: APROVAR\nNOTAS: ok\n{synth.MARK}\n"], [{"verdict": "pass"}])
    res = synth.synthesize(con, "q")
    assert res["ok"] and res["text"] == res["draft"] == "rascunho [1]" and [c[0] for c in calls] == ["cand", "adv"]
    synth.write_outputs(tmp_path, "q", res)
    assert "aprovada pelo Reviewer" in (tmp_path / "synthesis.md").read_text()


def test_defects_return_to_advisor_and_bad_citation_fails(monkeypatch, tmp_path):
    edit = f"DECISÃO: REESCREVER\nNOTAS: n\n{synth.MARK}\nfinal [9]"
    con, calls = _setup(monkeypatch, tmp_path, [edit] * 3, [{"verdict": "pass"}] * 3)  # Reviewer aprova, o código não
    res = synth.synthesize(con, "q")
    assert not res["ok"] and len(res["rounds"]) == 3 and res["invalid_citations"] == [9]
    assert "DEFEITOS APONTADOS" in calls[2][1]
    synth.write_outputs(tmp_path, "q", res)
    assert "REPROVADA" in (tmp_path / "synthesis.md").read_text()


def test_advisor_bad_format_raises(monkeypatch, tmp_path):
    con, _ = _setup(monkeypatch, tmp_path, ["texto solto", "de novo"], [])
    with pytest.raises(ValueError, match="formato"):
        synth.synthesize(con, "q")
