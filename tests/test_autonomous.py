"""/auto autônomo: poucas informações, uma confirmação e o relatório, sem conferência artigo por artigo."""
from lit_review.agents import survey
from lit_review.study import guide, mapping, protocol, recovery, screen, search, slr, snowball

from test_guide import CFG, world
from test_methods import SENT, make, setup


def test_do_plano_ao_relatorio_com_uma_so_confirmacao(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"], human_check=False)
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    con.execute("DELETE FROM protocols")
    replies, menus, said = iter(["a"]), [], []

    def ask(prompt):
        menus.append(prompt)
        return next(replies)  # qualquer segunda pergunta estoura aqui

    guide.run(con, tmp_path, CFG, ask=ask, say=said.append)
    text = "\n".join(said)
    assert len(menus) == 1 and "[a] começar" in menus[0] and "[c] quero conferir amostras" in menus[0]
    assert guide.state(con, tmp_path, "main") == ("done", None), text[-1500:]
    assert "sem pedir conferência" in text and "Sem verificação humana" in text and "Preciso de você" not in text
    assert not con.execute("SELECT 1 FROM samples").fetchone() and not con.execute("SELECT 1 FROM checks").fetchone()
    report = (tmp_path / "outputs" / "main" / "mapping.md").read_text()
    flow = (tmp_path / "outputs" / "main" / "flow.md").read_text()
    for doc in (report, flow):
        assert "No human verification" in doc and "random sample" not in doc and "Human verification sample" not in doc
    assert report.startswith("# Automated mapping")


def test_busca_ampla_e_corrigida_sem_perguntar(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, max_per_query=5,
             queries=[{"source": "arxiv", "query": "abs:softmax"}])
    con = setup(tmp_path, p)
    narrow = "abs:softmax AND abs:fpga"

    def page(query, pos):
        total = 3 if query == narrow else 900
        return [{"title": f"{query} {i}", "year": 2024, "source": "arxiv"} for i in range(3)], total, None

    monkeypatch.setattr(search, "PAGES", {"arxiv": page})
    monkeypatch.setattr(recovery, "chat_model", lambda *a, **k: recovery.Advice(diagnosis="ampla", new_query=narrow))
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: 1 / 0, say=lambda s: None)
    g.search("main", protocol.require(con, "main"))
    g.search("main", protocol.require(con, "main"))
    now = protocol.require(con, "main")
    assert now.queries[0].query == narrow and "correção automática" in protocol.render(con, "main")
    assert len(search.runs(con, "main", now)) == 1


def test_correcoes_automaticas_so_as_seguras():
    options = [("usar a consulta sugerida", {"q": 1}), ("modo piloto", {"pilot": 25}), ("retirar esta consulta", {"x": 1}),
               ("seguir sem a base scopus", {"y": 1})]
    assert guide.Guide.automatic_fix("too_many", True, options) == options[0]
    assert guide.Guide.automatic_fix("auth", False, options) == options[3]
    assert guide.Guide.automatic_fix("too_many", False, options[1:]) is None  # não vira piloto nem aumenta limite sozinho
    assert guide.Guide.automatic_fix("network", False, options[1:]) is None


def test_poucas_informacoes_no_inicio(tmp_path, monkeypatch):
    seen = {}

    def propose(root, study, methods, request, model, log=None):
        seen.update(methods=methods, request=request)

    monkeypatch.setattr(protocol, "propose", propose)
    replies = iter(["softmax em hardware", "só de 2024 em diante", ""])
    guide.Guide(None, tmp_path, CFG, ask=lambda p: next(replies), say=lambda s: None).new("main")
    assert seen["methods"] == ["slr"] and "só de 2024 em diante" in seen["request"]


def test_slr_sem_conferencia_declara_e_nao_se_diz_sistematica(tmp_path, monkeypatch):
    from test_methods import prepared

    p = make(methods=["slr"], human_check=False, known_papers=["Seed paper about softmax units"])
    con, models = prepared(tmp_path, monkeypatch, make())
    changed = p.model_copy(update={"methods": ["slr", "snowballing"]})
    method, tables, threats, _ = slr.sections(con, "main", changed, slr.studies(con, "main", changed))
    assert "This automated review follows the steps" in method and "systematic literature review follows a protocol" not in method
    assert "No human verification" in threats and "random samples" not in threats
