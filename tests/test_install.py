"""O que uma instalação nova precisa: o .env vazio do projeto não esconde o arquivo global."""
import os
import tomllib

from litsynth import accounts, doctor, project
from litsynth.db import connect
from litsynth.study import guide, protocol, search


def test_env_vazio_do_projeto_nao_esconde_o_global(tmp_path, monkeypatch):
    for name in ("ELSEVIER_API_KEY", "PROXY_USER", "UNPAYWALL_EMAIL", "SCOPUS", "PUCRS_USER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROXY_PASS", "do-shell")
    root = project.init(tmp_path / "p")
    glob = tmp_path / "global.env"
    glob.write_text("ELSEVIER_API_KEY=global-key\nPROXY_USER=global-user\n")
    monkeypatch.setenv("LITSYNTH_ENV", str(glob))
    project.load(root)
    assert os.environ["ELSEVIER_API_KEY"] == "global-key" and os.environ["PROXY_USER"] == "global-user"
    assert os.environ["PROXY_PASS"] == "do-shell" and "UNPAYWALL_EMAIL" not in os.environ
    (root / ".env").write_text("ELSEVIER_API_KEY=do-projeto\n")
    monkeypatch.delenv("ELSEVIER_API_KEY")
    project.load(root)
    assert os.environ["ELSEVIER_API_KEY"] == "do-projeto"


def test_status_de_login(monkeypatch):
    monkeypatch.setattr(accounts.backends, "find_cli", lambda p: None if p == "codex" else f"/bin/{p}")
    replies = {"claude": (1, '{"loggedIn": false}'), "opencode": (0, "OpenCode Go     OpenCode Go   stored")}
    monkeypatch.setattr(accounts, "_run", lambda args: replies[args[0].split("/")[-1]])
    assert accounts.detect() == {"claude": "no-login", "codex": "no-cli", "opencode": "ok"}
    replies.update(claude=(0, '{"loggedIn": true}'), opencode=(0, "No authenticated integrations"))
    assert accounts.status("claude") == "ok" and accounts.status("opencode") == "no-login"
    replies["claude"] = (2, "unknown command")
    assert accounts.status("claude") == "unknown"


def test_papeis_conforme_o_que_ha(tmp_path):
    def choose(*ready):
        return accounts.choose_models({p: "ok" if p in ready else "no-cli" for p in ("claude", "codex", "opencode")})

    full, notes = choose("claude", "codex", "opencode")
    assert full == {"advisor": "claude:sonnet", "candidate": accounts.DEEPSEEK, "reviewer": accounts.LUNA} and not notes
    pair, notes = choose("claude", "codex")
    assert pair == {"advisor": "claude:sonnet", "candidate": accounts.LUNA, "reviewer": "claude:haiku"}
    assert not any("enfraquece" in n for n in notes) and any("OpenCode" in n for n in notes)
    only, notes = choose("claude")
    assert only == {"advisor": "claude:sonnet", "candidate": "claude:haiku", "reviewer": "claude:haiku"}
    assert any("não instalado" in n for n in notes)
    assert choose("codex")[0] == {"advisor": accounts.TERRA, "candidate": accounts.LUNA, "reviewer": accounts.LUNA}
    assert choose("opencode", "codex")[0]["advisor"] == accounts.LUNA  # o Terra é só para quem tem apenas o Codex
    assert "enfraquece" in choose("codex")[1][0] and choose("opencode", "codex")[0]["reviewer"] == accounts.LUNA
    assert choose()[0] == {}
    cfg = tomllib.loads((project.init(tmp_path / "p", models=only) / "litsynth.toml").read_text())
    assert cfg["models"]["candidate"] == "claude:haiku" and cfg["models"]["browser"] == "qwen3.8-27b"


def test_sem_chave_o_scopus_nao_entra(tmp_path, monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    draft = protocol.Protocol(methods=["mapping"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"],
                              queries=[{"source": "scopus", "query": "TITLE(a)"}, {"source": "arxiv", "query": "abs:a"}])
    seen = {}

    def model(name, system, user, schema, **kw):
        seen["user"] = user
        return draft.model_copy(deep=True)

    monkeypatch.setattr(protocol, "chat_model", model)
    p = protocol.Protocol.model_validate_json(protocol.propose(tmp_path, "main", ["mapping"], "pergunta", "m").read_text())
    assert [q.source for q in p.queries] == ["arxiv"] and "ONLY for these): openalex, arxiv" in seen["user"]
    # protocolo escrito à mão com Scopus: o /auto não deixa aprovar sem a chave e oferece retirar
    (protocol.folder(tmp_path, "main") / "protocol.json").write_text(draft.model_dump_json())
    monkeypatch.setattr(search, "count", lambda q: 1)
    con = connect(tmp_path / "x.db")
    replies, menus = iter(["s", "a", "p"]), []

    def ask(prompt):
        menus.append(prompt)
        return next(replies)

    guide.run(con, tmp_path, {"models": {}}, "main", ask=ask, say=lambda s: None)
    assert "[a] começar" not in menus[0] and "[s] retirar" in menus[0] and "[a] começar" in menus[1]
    assert [q.source for q in protocol.require(con, "main").queries] == ["arxiv"]


def test_doctor_diz_como_corrigir(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "status", lambda p: {"claude": "no-cli", "codex": "no-login", "opencode": "ok"}[p])
    root = project.init(tmp_path / "p")
    res = {r["name"]: r for r in doctor.run(root, project.load(root))}
    assert "claude.ai/install.sh" in res["modelo advisor"]["fix"] and "codex login" in res["modelo reviewer"]["fix"]
    assert res["modelo reviewer"]["status"] == "fail" and res["banco"]["fix"] == ""
    text = doctor.render(list(res.values()))
    assert "-> " in text and "com FALHA" in text
