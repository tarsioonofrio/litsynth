"""Erros no /auto: repetir o passageiro sozinho, correção proposta pelo Advisor e aplicada só com a escolha do usuário."""
import httpx
import pytest

from lit_review import accounts
from lit_review.db import connect
from lit_review.study import guide, protocol, recovery, search

BIG = '("softmax") AND (hardware)'


def make(**kw):
    base = dict(methods=["mapping"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"],
                queries=[{"source": "openalex", "query": BIG}, {"source": "arxiv", "query": "abs:softmax"}], max_per_query=100,
                human_check=True)
    return protocol.Protocol(**(base | kw))


def setup(tmp_path, p=None):
    con = connect(tmp_path / "x.db")
    (protocol.folder(tmp_path, "main") / "protocol.json").write_text((p or make()).model_dump_json())
    protocol.approve(con, tmp_path, "main")
    return con


def pages(monkeypatch, totals, errors=None):
    errors = errors or {}

    def source(name):
        def get(query, pos):
            if errors.get(name):
                raise errors[name].pop(0)
            total = totals.get(query, 3)
            return [{"title": f"{name} {query} {i}", "year": 2024, "source": name} for i in range(total if total <= 100 else 1)], total, None
        return get

    monkeypatch.setattr(search, "PAGES", {s: source(s) for s in ("scopus", "openalex", "arxiv")})


def drive(con, tmp_path, replies, cfg=None):
    said, menus, answers = [], [], iter(replies)

    def ask(prompt):
        menus.append(prompt)
        return next(answers)

    g = guide.Guide(con, tmp_path, cfg or {"models": {"advisor": "claude:sonnet"}}, ask=ask, say=said.append)
    g.sleep = lambda s: None
    g.attended = True
    return g, said, menus


def test_classificacao():
    def status(code):
        r = httpx.Response(code, request=httpx.Request("GET", "http://x"))
        return httpx.HTTPStatusError("x", request=r.request, response=r)

    assert [recovery.classify(status(c)) for c in (401, 400, 503, 429, 418)] == ["auth", "query", "network", "network", "other"]
    assert recovery.classify(httpx.ConnectError("x")) == "network"
    assert recovery.classify(RuntimeError("OpenAlex: cota diária esgotada (429)")) == "quota"


def test_falha_passageira_repete_sozinha(tmp_path, monkeypatch):
    con = setup(tmp_path)
    pages(monkeypatch, {}, {"arxiv": [httpx.ConnectError("caiu")]})
    g, said, menus = drive(con, tmp_path, [])
    g.search("main", protocol.require(con, "main"))
    assert not menus and len(search.runs(con, "main", protocol.require(con, "main"))) == 2
    assert any("tentando de novo em 10s" in s for s in said)


def test_advisor_restringe_consulta_ate_caber_e_usuario_so_escolhe(tmp_path, monkeypatch):
    con = setup(tmp_path)
    narrow = '("softmax approximation") AND (FPGA)'
    pages(monkeypatch, {BIG: 5000, '("softmax") AND (FPGA)': 900, narrow: 40})
    proposals = iter(['("softmax") AND (FPGA', '("softmax") AND (FPGA)', narrow])  # sintaxe ruim, grande demais, boa
    seen = []

    def model(name, system, user, schema, **kw):
        seen.append(user)
        return schema(diagnosis="A consulta é ampla demais.", new_query=next(proposals))

    monkeypatch.setattr(recovery, "chat_model", model)
    g, said, menus = drive(con, tmp_path, ["1"])
    g.search("main", protocol.require(con, "main"))
    p = protocol.require(con, "main")
    assert p.queries[0].query == narrow and p.queries[1].query == "abs:softmax"
    assert "900 results" in seen[2] and "invalid" in seen[1]
    assert "usar a consulta sugerida (40 resultados)" in menus[0] and "aumentar o limite para 5000" in menus[0]
    assert "correção da busca (openalex, resultados demais)" in protocol.render(con, "main") and BIG in protocol.render(con, "main")
    g.search("main", p)
    assert len(search.runs(con, "main", p)) == 2 and len(menus) == 1


def test_sem_advisor_ainda_ha_opcoes_e_sem_acesso_retira_a_base(tmp_path, monkeypatch):
    con = setup(tmp_path)

    def denied():
        r = httpx.Response(401, request=httpx.Request("GET", "http://x"))
        return httpx.HTTPStatusError("401", request=r.request, response=r)

    pages(monkeypatch, {}, {"openalex": [denied()]})

    def broken(*a, **k):
        raise RuntimeError("sem modelo")

    monkeypatch.setattr(recovery, "chat_model", broken)
    g, said, menus = drive(con, tmp_path, ["2"])
    g.search("main", protocol.require(con, "main"))
    assert "modo piloto" in menus[0] and "retirar esta consulta" in menus[0] and "tentar de novo" not in menus[0]
    assert [q.source for q in protocol.require(con, "main").queries] == ["arxiv"]
    assert any("lit-review setup" in s for s in said)


def test_troca_de_modelo_quando_a_etapa_falha(tmp_path, monkeypatch):
    con = setup(tmp_path)
    (tmp_path / "lit-review.toml").write_text('[models]\nadvisor = "claude:sonnet"\ncandidate = "opencode:opencode-go/deepseek-v4.1-flash"\n')
    monkeypatch.setattr(accounts, "detect", lambda: {"claude": "ok", "codex": "no-login", "opencode": "ok"})
    monkeypatch.setattr(recovery, "chat_model", lambda *a, **k: recovery.Advice(diagnosis="Sem crédito no OpenCode."))
    monkeypatch.delenv("CANDIDATE_MODEL", raising=False)
    cfg = {"models": {"advisor": "claude:sonnet", "candidate": "opencode:opencode-go/deepseek-v4.1-flash"}}
    g, said, menus = drive(con, tmp_path, ["2"], cfg)
    g.troubleshoot("screen", "BackendError: opencode:opencode-go/deepseek-v4.1-flash falhou")
    assert "usar claude:haiku como candidate" in menus[0] and "Sem crédito" in "\n".join(said)
    assert 'candidate = "claude:haiku"' in (tmp_path / "lit-review.toml").read_text() and g.models["A"] == "claude:haiku"


def test_openalex_manda_a_chave_nos_dois_fluxos_e_explica_o_401(tmp_path, monkeypatch):
    import httpx
    from lit_review.study import search
    from lit_review.tools.search import common, openalex

    sent: list[dict] = []
    status = {"code": 200}

    def api(method, url, **kw):
        sent.append(dict(kw.get("params") or {}))
        body = {"meta": {"count": 0}, "results": []} if status["code"] == 200 else {"error": "API key required for cursor paging"}
        return httpx.Response(status["code"], json=body, request=httpx.Request(method, url))

    monkeypatch.setattr(common.httpx, "request", api)
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    monkeypatch.setenv("OPENALEX_API_KEY", "segredo-openalex")
    _, info = openalex.search("softmax", tmp_path)  # busca do fluxo antigo (/run)
    search._openalex_get({"filter": "x"})
    assert [x["api_key"] for x in sent] == ["segredo-openalex"] * 2
    assert "segredo-openalex" not in str(info) and all("segredo-openalex" not in f.read_text() for f in tmp_path.rglob("*.json"))
    status["code"] = 401
    monkeypatch.delenv("OPENALEX_API_KEY")
    with pytest.raises(RuntimeError, match="cursor paging.*lit-review setup") as e:
        search._openalex_get({"filter": "x"})
    assert recovery.classify(e.value) == "auth"
    status["code"] = 429
    with pytest.raises(RuntimeError, match="cota diária") as e:
        openalex.search("outra consulta", tmp_path)
    assert recovery.classify(e.value) == "quota"
