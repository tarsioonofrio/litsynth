"""Seleção por prioridade: o modelo pontua, o código ordena e corta, a pessoa decide."""
import json
from types import SimpleNamespace

import pytest

from lit_review import chat, project
from lit_review.study import advice, answers, edit, flow, guide, protocol, replay, screen, select, slr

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


def test_muda_o_ano_pelo_comando_e_pela_proposta_confirmada(tmp_path, monkeypatch, capsys):
    p, con = _many(tmp_path, monkeypatch)
    edit.apply(con, tmp_path, "main", "anos", "2025")
    assert protocol.require(con, "main").year_from == 2025 and len(screen.included(con, "main", protocol.require(con, "main"))[0]) == 2
    with pytest.raises(SystemExit):
        edit.apply(con, tmp_path, "main", "anos", "ontem")
    reply = "Posso tirar o recorte.\n\nPROPOSTA: /study set anos todos"
    c = SimpleNamespace(con=con, root=tmp_path, cfg={"models": {}}, ask=lambda q: "", history=lambda: [])
    chat.offer(c, reply)  # Enter não confirma
    assert protocol.require(con, "main").year_from == 2025
    c.ask = lambda q: "s"
    chat.offer(c, reply)
    assert protocol.require(con, "main").year_from is None and guide.state(con, tmp_path, "main")[0] == "checkpoint"
    assert protocol.amendments(con, "main")[-1].startswith("- Post hoc amendment, version 3: publication years changed")
    for bad in ("PROPOSTA: /study approve --reason x", "use /study set anos 2020"):
        assert not chat.PROPOSAL.findall(bad)
    before = protocol.latest(con, "main")[0]
    c.ask = lambda q: pytest.fail("não pergunta por proposta inválida")
    for bad in ("PROPOSTA: /study set anos 2020; /quit", "PROPOSTA: /study set anos 2020 --reason x",
                "PROPOSTA: /study set summary oi", "PROPOSTA: /study set anos 2020 --study ../fora"):
        chat.offer(c, bad)
    assert protocol.latest(con, "main")[0] == before


def test_troca_de_modelo_fica_registrada_e_o_replay_usa_o_modelo_de_cada_resposta(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    asked: list[str] = []
    g = guide.Guide(con, tmp_path, CFG, ask=lambda q: asked.append(q) or "cota esgotada", say=lambda *a: None)
    g.note_models()
    assert not asked and not protocol.amendments(con, "main")  # primeiro registro: não é troca
    g.cfg = {"models": CFG["models"] | {"advisor": "C2"}}
    g.note_models()
    g.note_models()
    assert len(asked) == 1
    assert "Model change (advisor): C to C2" in protocol.amendments(con, "main")[-1] and "cota esgotada" in protocol.amendments(con, "main")[-1]

    q = p.model_copy(update={"methods": ["slr"], "quality": ["ok?"], "extraction": []})
    version = slr.versions(q)["quality"]
    for cid, a in ((1, "old"), (2, "A")):
        for role, model in (("A", a), ("B", "B"), ("final", slr.RULE)):
            answers.save(con, "main", "quality", version, cid, role, model, [{"item": "Q1", "value": "no", "calls": '["x"]'}])
    seen = []

    def again(db, study, p_, models, say, workers, force):
        have = answers.load(db, study, "quality", version)
        for cid, a in ((1, "old"), (2, "A")):
            if cid not in have:
                seen.append((cid, models["A"], models["C"]))
                for role, model in (("A", a), ("B", "B"), ("final", slr.RULE)):
                    answers.save(db, study, "quality", version, cid, role, model, [{"item": "Q1", "value": "no"}])

    monkeypatch.setattr(slr, "quality", again)
    monkeypatch.setattr(slr, "extract", lambda *a: None)
    monkeypatch.setattr(replay.record, "read_calls", lambda root: [])
    found = replay.Results()
    src = SimpleNamespace(con=con, records=tmp_path, pdf=lambda *a: None)
    replay._answers(src, "main", q, {"A": "A", "B": "B", "C": "C2"}, SimpleNamespace(prefer=None), tmp_path, found)
    assert seen == [(1, "old", "C2"), (2, "A", "C2")] and [row[1] for row in found.rows] == [replay.SAME] * 2
