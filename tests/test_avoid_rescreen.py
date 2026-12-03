"""Mudar os critérios descarta a triagem: a aprovação avisa, pede confirmação e permite desfazer."""
import pytest

from litsynth.db import connect
from litsynth.study import edit, guide, protocol


def make(tmp_path):
    con = connect(tmp_path / "x.db")
    p = protocol.Protocol(methods=["mapping"], question="q", research_questions=["r1"], inclusion=["i1"], exclusion=["e1"],
                          queries=[protocol.Query(source="arxiv", query="abs:x")])
    folder = protocol.folder(tmp_path, "main")
    (folder / "protocol.json").write_text(p.model_dump_json(indent=2))
    protocol.approve(con, tmp_path, "main", "inicial")
    con.execute("INSERT INTO candidates(id,title,year,source) VALUES(1,'A',2025,'x')")
    con.execute("INSERT INTO decisions(study,phase,crit,candidate_id,role,model,decision) VALUES('main','title',?,1,'final','m','include')",
                (p.criteria_hash(),))
    con.commit()
    return con, p, folder / "protocol.json"


def test_conta_o_que_se_perde_e_mostra_os_campos(tmp_path):
    con, p, path = make(tmp_path)
    assert edit.lost_decisions(con, "main", p, p.model_copy(update={"research_questions": ["r1", "r2"]})) == 1
    assert edit.lost_decisions(con, "main", p, p.model_copy(update={"extraction": ["novo item"]})) == 0
    assert edit.lost_decisions(con, "main", p, p.model_copy(update={"year_from": 2024})) == 0
    new = p.model_copy(update={"inclusion": ["i2"], "extraction": ["x"]})
    assert edit.criteria_changes(p, new) == ["inclusion"] and set(edit.changed_fields(p, new)) == {"inclusion", "extraction"}


def test_revert_volta_ao_aprovado_e_guarda_o_rascunho(tmp_path):
    con, p, path = make(tmp_path)
    path.write_text(p.model_copy(update={"inclusion": ["outra"]}).model_dump_json(indent=2))
    assert protocol.revert(con, tmp_path, "main") == 1
    assert protocol.Protocol.model_validate_json(path.read_text()) == p
    assert "outra" in path.with_name("protocol.json.bak").read_text()


def test_aprovar_com_critério_mudado_pede_confirmacao_e_r_desfaz(tmp_path, monkeypatch):
    con, p, path = make(tmp_path)
    path.write_text(p.model_copy(update={"research_questions": ["r1", "r2"]}).model_dump_json(indent=2))
    monkeypatch.setattr(guide.Guide, "count", lambda self, q: (10, []))
    monkeypatch.setattr(guide.Guide, "show_summary", lambda *a, **k: None)
    said, menus = [], []
    answers = iter(["a", "", "r", "a"])  # aprova -> não confirma -> desfaz -> aprova sem mudanças

    def request(self, prompt, options):
        menus.append(dict(options))
        return next(answers), None

    monkeypatch.setattr(guide.Guide, "request", request)
    g = guide.Guide(con, tmp_path, {"models": {}}, ask=lambda prompt: (said.append(prompt), "")[1], say=said.append)
    g.approve("main")
    text = "\n".join(said)
    assert "REFAZ a triagem" in text and "research_questions" in text and "Digite 'refazer'" in text
    assert "r" in menus[0] and menus[0]["r"].startswith("desfazer")
    assert protocol.latest(con, "main")[0] == 1 and protocol.Protocol.model_validate_json(path.read_text()) == p
