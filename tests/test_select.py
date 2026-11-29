"""Seleção por prioridade: o modelo pontua, o código ordena e corta, a pessoa decide."""
import json
from types import SimpleNamespace

from lit_review import project
from lit_review.study import advice, answers, flow, guide, protocol, replay, screen, select

from test_guide import CFG, _many

SCORES = {1: 0, 2: 1, 3: 2, 4: 2}


def models(monkeypatch):
    seen = []

    def scorer(name, system, user, schema, **kw):
        ids = [i for i in SCORES if f"[id {i}]" in user]
        seen.append((name, ids))
        wanted = user.split("ITEMS TO SCORE: ")[1].split("\n")[0].split(", ")
        return schema(papers=[select.Paper(id=i, scores=[select.Item(item=x, score=SCORES[i]) for x in wanted]) for i in ids])

    monkeypatch.setattr(select, "chat_model", scorer)
    monkeypatch.setattr(advice, "chat_model", lambda name, system, user, schema, **kw: schema(studies=2, reason="Bastam duas."))
    monkeypatch.setattr(select.semanticscholar, "citations", lambda rows, cache: {1: 500, 3: 1})
    return seen


def test_escolhe_os_mais_importantes_e_declara_a_regra(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    seen = models(monkeypatch)
    replies = iter(["m", "hardware measurements", "a"])
    said: list[str] = []
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: next(replies), say=said.append)
    g.step("main", *guide.state(con, tmp_path, "main"))
    new = protocol.require(con, "main")
    assert new.selection_limit == 2 and new.priorities == ["hardware measurements"] and new.criteria_hash() == p.criteria_hash()
    assert [r["id"] for r in screen.included(con, "main", new)[0]] == [3, 4]
    assert {name for name, _ in seen} == {"A", "B"} and any("Advisor recomenda 2" in x for x in said)
    assert guide.state(con, tmp_path, "main") == ("fetch", None)
    shown = project.status_text(con, {"name": "x"}, tmp_path)
    assert "título e resumo: 4 incluídos" in shown and "seguem 2" in shown and "plano: nenhum" not in shown
    flow.write_flow(con, tmp_path, "main", new)
    out = tmp_path / "outputs" / "main"
    text = (out / "flow.md").read_text()
    assert "Not prioritised, not read" in text and "Prioritised review, not exhaustive: 2 records" in text
    assert "priority selection rule changed" in text and "| Full texts sought | [2]" in text
    assert (out / "selection.csv").read_text().count("\n") == 5

    # mudar a quantidade e forçar não chama modelo de novo; quem fica sem nota é pontuado antes de seguir
    n = len(seen)
    guide.ask_selection(con, "main")
    assert guide.state(con, tmp_path, "main") == ("select", None)
    replies = iter(["", "3", "+1 -4", "a"])
    g.step("main", "select", None)
    new = protocol.require(con, "main")
    assert len(seen) == n and new.force_in == [1] and new.force_out == [4]
    assert [r["id"] for r in screen.included(con, "main", new)[0]] == [1, 2, 3]
    con.execute("DELETE FROM answers WHERE kind='priority' AND candidate_id=2")
    assert guide.state(con, tmp_path, "main") == ("prioritize", None)
    g.step("main", "prioritize", None)
    assert guide.state(con, tmp_path, "main") == ("fetch", None)


def test_excluido_na_leitura_abre_vaga_para_o_proximo(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    models(monkeypatch)
    replies = iter(["m", "", "a"])
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: next(replies), say=lambda *a: None)
    g.step("main", *guide.state(con, tmp_path, "main"))
    new = protocol.require(con, "main")
    first = {1, 2, 3, 4} - select.deferred(con, "main", new)
    assert first == {3, 4}
    screen._save(con, "main", "fulltext", new.criteria_hash(), 3, "final", "C",
                 screen.Ruling(decision="exclude", criterion="E1", reason="x"))
    assert {1, 2, 3, 4} - select.deferred(con, "main", new) == {2, 4, 3}  # 3 saiu da disputa: continua no registro como excluído
    assert flow.numbers(con, "main", new)["phases"]["fulltext"]["not_prioritised"] == 1
    con.execute("INSERT INTO pdfs(candidate_id,status,error) VALUES(4,'failed','sem acesso')")  # sem texto: abre vaga
    assert {1, 2, 3, 4} - select.deferred(con, "main", new) == {1, 2, 3, 4}
    assert flow.numbers(con, "main", new)["phases"]["fulltext"]["not_retrieved"] >= 1


def test_replay_confere_as_notas_nas_respostas_gravadas(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    answers.save(con, "main", select.KIND, "v", 1, "final", "A", [{"item": "RQ1", "value": "2", "calls": '["c1"]'}])
    answers.save(con, "main", select.KIND, "v", 2, "final", "A", [{"item": "RQ1", "value": "2", "calls": '["c1"]'}])
    said = {"papers": [{"id": 1, "scores": [{"item": "RQ1", "score": 2}]}, {"id": 2, "scores": [{"item": "RQ1", "score": 0}]}]}
    monkeypatch.setattr(replay.record, "read_calls", lambda root: [{"id": "c1", "response": json.dumps(said)}])
    found = replay.Results()
    replay._priorities(SimpleNamespace(con=con, records=tmp_path), "main", found)
    assert [row[1] for row in found.rows] == [replay.SAME, replay.DIFF]
