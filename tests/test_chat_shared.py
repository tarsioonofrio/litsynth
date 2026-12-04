"""The Advisor gets to see the output of the diagnostic commands the user ran."""
from litsynth import chat, project


def make(tmp_path):
    root = project.init(tmp_path / "p")
    return chat.Chat(root, project.load(root))


def test_doctor_output_enters_conversation_without_secrets(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENALEX_API_KEY", "segredo-super-longo-123")
    c = make(tmp_path)
    monkeypatch.setitem(chat.COMMANDS, "doctor", (lambda c, a: print("\x1b[31mFALHA\x1b[0m openalex chave segredo-super-longo-123"), "x"))
    chat._handle(c, "/doctor")
    assert "FALHA" in capsys.readouterr().out  # the screen stays the same
    last = c.history()[-1]["content"]
    assert last.startswith("[Output of /doctor") and "FALHA openalex" in last
    assert "segredo-super-longo-123" not in last and "\x1b" not in last


def test_only_what_the_program_computes(tmp_path, monkeypatch):
    c = make(tmp_path)
    for name in ("ask", "read", "outline", "auto"):
        assert not chat.shares_output(name, [])
    assert chat.shares_output("study", ["quota"]) and not chat.shares_output("study", ["fetch"])
    monkeypatch.setitem(chat.COMMANDS, "read", (lambda c, a: print("texto do artigo"), "x"))
    chat._handle(c, "/read x")
    assert c.history() == []


def test_command_error_goes_too_and_long_output_is_cut(tmp_path, monkeypatch):
    c = make(tmp_path)

    def boom(c, a):
        print("x" * 20000)
        raise RuntimeError("quebrou")

    monkeypatch.setitem(chat.COMMANDS, "status", (boom, "x"))
    chat._handle(c, "/status")
    last = c.history()[-1]["content"]
    assert "cut" in last and "quebrou" in last and len(last) < chat.SHARED_MAX + 300
