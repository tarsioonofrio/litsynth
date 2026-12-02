"""/auto autônomo: poucas informações, o plano, o início de cada etapa e o relatório, sem conferência artigo por artigo."""
from litsynth.agents import survey
from litsynth.study import guide, mapping, overview, protocol, recovery, screen, search, slr, snowball

from test_guide import CFG, world
from test_methods import SENT, make, setup


def test_do_plano_ao_relatorio_com_uma_so_confirmacao(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"], human_check=False)
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    con.execute("DELETE FROM protocols")
    menus, said = [], []

    def ask(prompt):
        menus.append(prompt)
        if "[a] começar" in prompt:
            return "a"
        # fora o plano, só o início das etapas e o resultado de cada estudo concluído
        assert "Enter para começar" in prompt or "Para onde seguir?" in prompt, prompt
        return ""

    guide.run(con, tmp_path, CFG, ask=ask, say=said.append)
    text = "\n".join(said)
    assert "[a] começar" in menus[0] and "[c] quero conferir amostras" in menus[0]
    starts = [x for x in said if x.startswith("\nAntes de começar")]
    # este estudo parte só do conjunto inicial: não há etapa de bases
    results = [x for x in menus if "Para onde seguir?" in x]
    assert results and "=== Snowballing concluído ===" in text
    assert len(starts) == len(menus) - 1 - len(results) and "o snowballing" in starts[0] and "o mapeamento" in starts[-1]
    assert any("o snowballing (rodada 1)" in x for x in starts) and "Estimativa para o snowballing:" in text
    combined = (tmp_path / "outputs" / "main" / "report.md").read_text()
    assert [x for x in combined.splitlines() if x.startswith("## ")] == [
        "## 1. Snowballing {#snowballing}", "## 2. Mapping study {#mapping-study}"]
    assert "### Mapped studies" in combined and 'id="snowballing"' in (tmp_path / "outputs" / "main" / "report.html").read_text()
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
    assert guide.Guide.automatic_fix("auth", False, options) is None  # retirar a base por falha de acesso só a pessoa escolhe
    assert guide.Guide.automatic_fix("too_many", False, options[1:]) is None  # não vira piloto nem aumenta limite sozinho
    assert guide.Guide.automatic_fix("network", False, options[1:]) is None


def test_poucas_informacoes_no_inicio(tmp_path, monkeypatch):
    seen = {}

    def propose(root, study, methods, request, model, log=None, previous=None):
        seen.update(methods=methods, request=request)

    monkeypatch.setattr(protocol, "propose", propose)
    replies = iter(["softmax em hardware, só de 2024 em diante"])
    guide.Guide(None, tmp_path, CFG, ask=lambda p: next(replies), say=lambda s: None).new("main")
    assert seen["methods"] is None and "só de 2024 em diante" in seen["request"]
    assert (tmp_path / "outputs" / "main" / "request.txt").read_text().startswith("USER: softmax")


def test_slr_sem_conferencia_declara_e_nao_se_diz_sistematica(tmp_path, monkeypatch):
    from test_methods import prepared

    p = make(methods=["review"], human_check=False, known_papers=["Seed paper about softmax units"])
    con, models = prepared(tmp_path, monkeypatch, make())
    changed = p.model_copy(update={"methods": ["review", "snowballing"]})
    method, tables, threats, _ = slr.sections(con, "main", changed, slr.studies(con, "main", changed))
    assert "This automated review follows the steps" in method and "systematic literature review follows a protocol" not in method
    assert "No human verification" in threats and "random samples" not in threats


def test_sementes_saem_do_texto_e_nada_e_inventado(tmp_path, monkeypatch):
    text = ("USER: softmax em hardware. Não podem faltar:\n- Efficient Attention: Attention with Linear Complex-\nities (2021)\n"
            "- https://arxiv.org/abs/2009.14794v4\n- doi 10.1145/ABC.123\nASSISTANT: talvez Paper Que O Advisor Sugeriu Sozinho")
    wanted = ["Efficient Attention: Attention with Linear Complexities", "arXiv:2009.14794", "10.1145/abc.123"]
    invented = ["Paper Que O Advisor Sugeriu Sozinho", "arXiv:1706.03762", "10.9999/nada", "attention"]
    monkeypatch.setattr(protocol, "chat_model", lambda *a, **k: make(methods=["mapping"], known_papers=wanted + invented))
    path = protocol.propose(tmp_path, "main", ["mapping"], text, "m")
    assert protocol.Protocol.model_validate_json(path.read_text()).known_papers == wanted


def test_sementes_entram_mesmo_sem_snowballing(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, known_papers=["arXiv:2009.14794"],
             queries=[{"source": "arxiv", "query": "abs:softmax"}])
    con = setup(tmp_path, p)
    con.execute("INSERT INTO candidates(id,title,arxiv_id,year) VALUES(7,'Rethinking Attention with Performers','2009.14794v4',2020)")
    monkeypatch.setattr(search, "PAGES", {"arxiv": lambda q, pos: ([{"title": "Other", "year": 2024, "source": "arxiv"}], 1, None)})
    search.run_queries(con, tmp_path / "c", "main", p, lambda s: None)
    assert guide.state(con, tmp_path, "main") == ("start_set", None)
    assert snowball.start_set(con, "main", p, lambda s: None) == 0
    assert 7 in [r["id"] for r in search.records(con, "main", p)] and guide.state(con, tmp_path, "main") == ("screen", "title")
    assert search.known_found(con, "main", p) == [("arXiv:2009.14794", False)]  # a consulta não achou, e isso é dito
    con.execute("INSERT INTO snow_runs(study,iteration,parent_id,direction,source,found,complete,note) VALUES('main',1,7,'forward','x',1,1,'')")
    con.execute("INSERT INTO snow_links VALUES(last_insert_rowid(), 99)")
    assert 99 not in [r["id"] for r in search.records(con, "main", p)]


def test_pausar_antes_da_etapa_nao_gasta_e_pergunta_de_novo(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "arxiv", "query": "abs:softmax"}])
    con = setup(tmp_path, p)
    monkeypatch.setattr(search, "count", lambda q: 120)
    asked, said = [], []

    def ask(prompt):
        asked.append(prompt)
        return "p"

    for _ in range(2):
        guide.run(con, tmp_path, CFG, ask=ask, say=said.append)
    assert len(asked) == 2 and all("Enter para começar" in a for a in asked) and said[-1] == guide.RESUME
    assert not con.execute("SELECT 1 FROM decisions").fetchone() and not con.execute("SELECT 1 FROM query_runs").fetchone()
    assert "Estimativa para a busca em bases: até 120 registros" in "\n".join(said)
    monkeypatch.setattr(search, "PAGES", {"arxiv": lambda q, pos: ([{"title": "A", "year": 2024, "source": "arxiv"}], 1, None)})
    search.run_queries(con, tmp_path / "c", "main", p, lambda s: None)
    doc = overview.build(con, tmp_path, "main", p).read_text()
    assert "## 1. Database search" in doc and "| arxiv | `abs:softmax` | 1 |" in doc and "| Unique records | 1 |" in doc


def test_revisao_tem_secao_propria_e_estimativa(tmp_path, monkeypatch):
    from litsynth.study import estimate
    from test_methods import prepared

    con, models = prepared(tmp_path, monkeypatch, make())
    p = protocol.require(con, "main")
    text = "\n".join(estimate.stage(con, tmp_path, "main", p, {"A": "claude:haiku", "B": "codex:x", "C": "claude:sonnet"}, "review"))
    assert "a revisão sistemática" in text and "de 5 h" in text and "Codex: não medido" in text and "qualidade" in text
    assert "classificação" not in text
    both = p.model_copy(update={"methods": ["mapping", "review"]})
    doc = overview.build(con, tmp_path, "main", both).read_text()
    assert "## 1. Mapping study" in doc and "## 2. Systematic review" in doc and overview.PENDING in doc


def _answers(*first):
    """Responde as paradas em ordem; o que não foi previsto pausa."""
    replies, asked = iter(first), []

    def ask(prompt):
        asked.append(prompt)
        return next(replies, "p")

    return ask, asked


def test_limitar_antes_da_busca_refaz_a_conta_e_grava_no_protocolo(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "arxiv", "query": "abs:softmax"}])
    con = setup(tmp_path, p)
    monkeypatch.setattr(search, "count", lambda q: 2000)
    monkeypatch.setattr(search, "PAGES", {"arxiv": lambda q, pos: ([{"title": "A", "year": 2024, "source": "arxiv"}], 1, None)})
    monkeypatch.setattr(search, "fill_abstracts", lambda *a: None)
    ask, asked = _answers("muitos", "50", "")
    said = []
    cfg = {**CFG, "models": {"candidate": "claude:haiku", "reviewer": "claude:haiku", "advisor": "claude:sonnet"}}
    guide.run(con, tmp_path, cfg, ask=ask, say=said.append)
    text = "\n".join(said)
    assert "Não entendi." in text and "no máximo 50" in text and "todos (~640)" in text and "Esta etapa com outra quantidade" in text
    assert "um número para limitar" in asked[0] and "Enter para começar com no máximo 50 artigos" in asked[2]
    now = protocol.require(con, "main")
    assert now.selection_limit == 50 and "Set before screening" in protocol.render(con, "main")
    # confirmado o limite, a busca não é perguntada de novo
    assert sum(x.startswith("\nAntes de começar a busca em bases") for x in said) == 1


def test_limitar_com_registros_triados_abre_a_selecao(tmp_path, monkeypatch):
    from test_methods import prepared

    con, models = prepared(tmp_path, monkeypatch, make(human_check=False))
    p = protocol.require(con, "main")
    chosen = []
    monkeypatch.setattr(guide.Guide, "select", lambda self, study, q, wanted=0: chosen.append(wanted))
    ask, asked = _answers("1", "")
    g = guide.Guide(con, tmp_path, CFG, ask=ask, say=lambda s: None)
    try:
        g.gate("main", p, "quality", None)
        raise AssertionError("devia recalcular o passo")
    except guide.Replan:
        pass
    assert chosen == [1] and len(asked) == 2
    ask, asked = _answers("7", "")  # na triagem por resumo não há quantidade a escolher
    g = guide.Guide(con, tmp_path, CFG, ask=ask, say=lambda s: None)
    try:
        g.gate("main", p, "screen", "title")
    except guide.Pause:
        pass
    assert "um número" not in asked[0] and chosen == [1]
