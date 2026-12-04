"""O Advisor passa a ver a saída dos comandos de diagnóstico que o usuário rodou."""
from litsynth import chat, project


def make(tmp_path):
    root = project.init(tmp_path / "p")
    return chat.Chat(root, project.load(root))


def test_saida_do_doctor_entra_na_conversa_sem_segredos(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENALEX_API_KEY", "segredo-super-longo-123")
    c = make(tmp_path)
    monkeypatch.setitem(chat.COMMANDS, "doctor", (lambda c, a: print("\x1b[31mFALHA\x1b[0m openalex chave segredo-super-longo-123"), "x"))
    chat._handle(c, "/doctor")
    assert "FALHA" in capsys.readouterr().out  # a tela continua igual
    last = c.history()[-1]["content"]
    assert last.startswith("[Output of /doctor") and "FALHA openalex" in last
    assert "segredo-super-longo-123" not in last and "\x1b" not in last


def test_so_o_que_o_programa_calcula(tmp_path, monkeypatch):
    c = make(tmp_path)
    for name in ("ask", "read", "outline", "auto"):
        assert not chat.shares_output(name, [])
    assert chat.shares_output("study", ["quota"]) and not chat.shares_output("study", ["fetch"])
    monkeypatch.setitem(chat.COMMANDS, "read", (lambda c, a: print("texto do artigo"), "x"))
    chat._handle(c, "/read x")
    assert c.history() == []


def test_erro_do_comando_tambem_vai_e_saida_longa_e_cortada(tmp_path, monkeypatch):
    c = make(tmp_path)

    def boom(c, a):
        print("x" * 20000)
        raise RuntimeError("quebrou")

    monkeypatch.setitem(chat.COMMANDS, "status", (boom, "x"))
    chat._handle(c, "/status")
    last = c.history()[-1]["content"]
    assert "cortado" in last and "quebrou" in last and len(last) < chat.SHARED_MAX + 300
