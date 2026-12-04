"""Uso simples: entrada única, plano em linguagem comum, mudanças por escrito, etapas numeradas, menos comandos à vista."""
from litsynth import accounts, chat, quickstart, setup_cmd
from litsynth.db import connect
from litsynth.study import guide, protocol, search


def make(**kw):
    base = dict(methods=["mapping"], question="Which units approximate softmax?", research_questions=["r"], inclusion=["Hardware."],
                exclusion=["Software only."], queries=[{"source": "arxiv", "query": "abs:softmax"}])
    return protocol.Protocol(**(base | kw))


def test_plano_em_portugues_e_mudanca_por_escrito(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    first = make(summary="- Vou procurar unidades de softmax em hardware.")
    first.summary_of = first.summary_key()
    (protocol.folder(tmp_path, "main") / "protocol.json").write_text(first.model_dump_json())
    monkeypatch.setattr(search, "count", lambda q: 120)
    page = lambda query, pos: ([{"title": "A paper", "year": 2024, "source": "arxiv"}], 1, None)  # noqa: E731
    monkeypatch.setattr(search, "PAGES", {"arxiv": page})
    asked = []

    def model(name, system, user, schema, **kw):
        asked.append(user)
        return make(exclusion=["Software only.", "Surveys."], summary="- Agora sem artigos de revisão.")

    monkeypatch.setattr(protocol, "chat_model", model)
    replies, said, menus = iter(["x", "tire os artigos de revisão", "d", "a", "", "", "p"]), [], []  # busca; vê o resultado; pausa na triagem

    def ask(prompt):
        menus.append(prompt)
        return next(replies)

    guide.run(con, tmp_path, {"models": {"advisor": "a"}}, "main", ask=ask, say=said.append)
    text = "\n".join(said)
    before_details = text.split("Protocolo —")[0]
    assert "- Vou procurar unidades" in before_details and "Software only." not in before_details and "abs:softmax" not in before_details
    assert "cerca de 120 resultados" in text and "tire os artigos de revisão" in asked[0] and "- Agora sem artigos de revisão." in text
    assert "abs:softmax" in text and "[e] editar" not in "".join(menus) and "escreva o que quer mudar" in menus[0]
    p = protocol.require(con, "main")
    assert p.exclusion[-1] == "Surveys." and "Plano aprovado" in text
    assert "=== Etapa 1 — Plano" in text and "=== Etapa 2 de 5 — Busca" in text and "=== Etapa 3 de 5 — Triagem por resumo" in text


def test_resumo_desatualizado_nao_e_mostrado(tmp_path):
    p = make(summary="- resumo antigo")
    p.summary_of = p.summary_key()
    changed = p.model_copy(update={"exclusion": ["Outra coisa."]})
    said = []
    guide.Guide(None, tmp_path, {"models": {}}, say=said.append).show_summary(changed, 0, [])
    assert "resumo antigo" not in "\n".join(said) and "Outra coisa." in "\n".join(said)


def test_ajuda_mostra_so_o_principal(tmp_path, capsys):
    chat._help(None, [])
    short = capsys.readouterr().out
    assert "/auto" in short and "/approve" not in short and "/help tudo" in short
    chat._help(None, ["tudo"])
    assert "/approve" in capsys.readouterr().out
    assert [s[0] for s in chat.suggestions("/")][0] == "auto"


def test_entrada_unica(tmp_path, monkeypatch):
    env = tmp_path / "env"
    monkeypatch.setenv("LITSYNTH_ENV", str(env))
    ran = []
    monkeypatch.setattr(setup_cmd, "run", lambda root, ask, say, first_run: ran.append(env.write_text("")))
    monkeypatch.setattr(accounts, "detect", lambda: {"claude": "ok", "codex": "no-cli", "opencode": "no-cli"})
    here = tmp_path / "tema"
    here.mkdir()
    assert quickstart.prepare(here, ask=lambda p: "n", say=lambda s: None) is None and not (here / "litsynth.toml").exists()
    root, first = quickstart.prepare(here, ask=lambda p: "", say=lambda s: None)
    assert root == here and first == "/auto" and 'candidate = "claude:haiku"' in (here / "litsynth.toml").read_text()
    assert len(ran) == 1  # o preparo da máquina só roda uma vez
    con = connect(root / "litsynth.db")
    con.execute("INSERT INTO chat(role, content) VALUES('user','oi')")
    con.commit()
    assert quickstart.prepare(here, ask=lambda p: 1 / 0, say=lambda s: None) == (here, None)
