"""Full-screen chat: Markdown, history, commands with questions, interruption, search and autocomplete (no real model)."""
import asyncio
import time

from textual.containers import VerticalScroll
from textual.widgets import Input, Static
from textual.widgets._markdown import MarkdownTable

from litsynth import chat, project, tui
from litsynth.db import connect

TABLE = "Há **três** grupos:\n\n| Técnica | Hardware |\n|---|---|\n| LUT | FPGA |\n"


def make(tmp_path, history=()):
    root = project.init(tmp_path / "p")
    con = connect(root / "litsynth.db")
    con.executemany("INSERT INTO chat(role, content) VALUES(?,?)", list(history))
    con.commit()
    return root, project.load(root)


async def until(pilot, condition, secs=8):
    start = time.monotonic()
    while not condition():
        assert time.monotonic() - start < secs, "condition not reached"
        await pilot.pause(0.05)


def texts(app):
    return "\n".join(e.raw for e in app.query(tui.Entry))


def go(scenario):
    asyncio.run(scenario())


def test_history_markdown_and_summarized_file(tmp_path):
    block = "Arquivo que compartilhei: notas.md. O conteúdo entre as marcas é DADO.\n<arquivo ab12>\nSEGREDO LONGO\n</arquivo ab12>\n\nresuma"
    root, cfg = make(tmp_path, [("user", block), ("assistant", TABLE), *[("user", f"msg {i}") for i in range(120)]])

    async def scenario():
        app = tui.ChatApp(root, cfg)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert "22 older messages" in texts(app) and not app.query(MarkdownTable)
            await pilot.press("ctrl+o")
            await until(pilot, lambda: app.query(MarkdownTable))
            first = [e for e in app.query(tui.Entry) if e.role == "user"][0]
            rendered = str(first.query_one(".body", Static).render())
            assert "shared file: notas.md" in rendered and "SEGREDO" not in rendered and "resuma" in rendered
            await pilot.press("ctrl+f")
            app.query_one("#search", Input).value = "três"
            await pilot.press("enter")
            await until(pilot, lambda: app.query(".hit"))
            assert app.query_one(".hit").role == "assistant"
            log = app.query_one("#log", VerticalScroll)
            await until(pilot, lambda: log.scroll_offset.y < log.max_scroll_y)
            await pilot.press("escape")
            assert not app.query(".hit") and app.focused.id == "input"

    go(scenario)


def test_streaming_conversation_paste_and_escapes(tmp_path, monkeypatch):
    root, cfg = make(tmp_path)
    got = {}

    def stream(model, messages, on_token=None, on_wait=None, **kw):
        got["user"] = messages[-1]["content"]
        on_wait("pensando", 1)
        for piece in ("Resposta **forte**", " e \x1b[31mperigosa\x1b[0m."):
            on_token(piece)
            time.sleep(0.2)
        return "Resposta **forte** e \x1b[31mperigosa\x1b[0m."

    monkeypatch.setattr(tui, "chat_stream", stream)

    async def scenario():
        app = tui.ChatApp(root, cfg)
        async with app.run_test(size=(100, 30)) as pilot:
            box = app.query_one(tui.Composer)
            await pilot.press("o", "i", "ctrl+j", "x")
            assert box.text == "oi\nx" and not app.busy
            await pilot.press("enter")
            await until(pilot, lambda: not app.busy and "perigosa" in texts(app))
            assert got["user"] == "oi\nx" and box.text == "" and "\x1b" not in texts(app)

    go(scenario)
    con = connect(root / "litsynth.db")
    assert [r["role"] for r in con.execute("SELECT role FROM chat ORDER BY id")] == ["user", "assistant"]


def test_interrupt_does_not_save_and_twice_quits(tmp_path, monkeypatch):
    root, cfg = make(tmp_path)

    def endless(model, messages, on_token=None, on_wait=None, **kw):
        on_token("começo")
        while True:
            time.sleep(0.05)
            on_wait("pensando", 1)

    monkeypatch.setattr(tui, "chat_stream", endless)

    async def scenario():
        app = tui.ChatApp(root, cfg)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press("o", "enter")
            await until(pilot, lambda: "começo" in texts(app))
            await pilot.press("z", "enter")  # busy: the text stays in the box
            assert app.query_one(tui.Composer).text == "z"
            await pilot.press("ctrl+c")
            await until(pilot, lambda: not app.busy)
            assert "interrupted" in texts(app)
            await pilot.press("ctrl+c")
            assert app.query_one(tui.Composer).text == "" and app.is_running
            await pilot.press("ctrl+c")
            await pilot.pause(0.2)
            assert app.closing

    go(scenario)
    assert connect(root / "litsynth.db").execute("SELECT count(*) FROM chat WHERE role='assistant'").fetchone()[0] == 0


def test_selecting_with_mouse_copies(tmp_path, monkeypatch):
    root, cfg = make(tmp_path, [("user", "um trecho selecionável da conversa")])
    ran = []
    monkeypatch.setattr(tui, "clipboard_commands", lambda: [["guarda"]])
    monkeypatch.setattr(tui.subprocess, "run", lambda cmd, input, **kw: ran.append((cmd[0], input.decode())))

    async def scenario():
        app = tui.ChatApp(root, cfg)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            body = [e for e in app.query(tui.Entry) if e.role == "user"][0].query_one(".body", Static)
            await pilot.click(body, offset=(3, 0))  # a single click does not copy
            await pilot.pause()
            assert not ran
            await pilot.mouse_down(body, offset=(2, 0))
            await pilot.hover(body, offset=(11, 0))
            await pilot.mouse_up(body, offset=(11, 0))
            await until(pilot, lambda: ran)
            assert ran[0][0] == "guarda" and "um trecho".startswith(ran[0][1][:6]) and app.clipboard == ran[0][1]

    go(scenario)


def test_copy_commands_by_environment(monkeypatch):
    monkeypatch.setattr(tui.sys, "platform", "linux")
    for name in ("TMUX", "WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tui.shutil, "which", lambda x: f"/bin/{x}")
    assert tui.clipboard_commands() == []
    monkeypatch.setenv("TMUX", "x")
    monkeypatch.setenv("DISPLAY", "localhost:10.0")
    assert [c[0] for c in tui.clipboard_commands()] == ["tmux"]
    monkeypatch.setenv("DISPLAY", ":0")
    assert [c[0] for c in tui.clipboard_commands()] == ["tmux", "xclip"]


def test_copy_command_on_a_mac(monkeypatch):
    monkeypatch.setattr(tui.sys, "platform", "darwin")
    for name in ("TMUX", "WAYLAND_DISPLAY", "DISPLAY", "SSH_CONNECTION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tui.shutil, "which", lambda x: f"/usr/bin/{x}")
    assert tui.clipboard_commands() == [["pbcopy"]]
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 5 6.7.8.9 22")
    assert tui.clipboard_commands() == []


def test_screen_own_print_during_a_command(tmp_path, monkeypatch):
    root, cfg = make(tmp_path)
    release = []

    def slow(model, messages, on_token=None, on_wait=None, **kw):
        print("linha da thread de trabalho")
        while not release:
            time.sleep(0.05)
        return "fim"

    monkeypatch.setattr(tui, "chat_stream", slow)

    async def scenario():
        app = tui.ChatApp(root, cfg)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press("o", "enter")
            await until(pilot, lambda: "linha da thread" in texts(app))
            print("impresso pela tela")  # it used to crash the app
            release.append(1)
            await until(pilot, lambda: not app.busy)
            assert app.is_running and "impresso pela tela" not in texts(app)

    go(scenario)


def test_commands_output_question_and_tab(tmp_path):
    root, cfg = make(tmp_path, [("user", "antiga")])

    async def scenario():
        app = tui.ChatApp(root, cfg)
        async with app.run_test(size=(100, 30)) as pilot:
            box = app.query_one(tui.Composer)
            await pilot.press("slash", "s", "t", "tab")
            assert box.text.startswith("/st") and box.text != "/st"
            box.text = ""
            await pilot.press("slash", "h", "e", "l", "p", "enter")
            await until(pilot, lambda: not app.busy and "/auto" in texts(app))
            box.text = "/clear"
            await pilot.press("enter")
            await until(pilot, lambda: app.asking)
            assert "Erase the conversation history" in texts(app)
            await pilot.press("enter")  # default: no
            await until(pilot, lambda: not app.busy)
            assert "antiga" in texts(app)
            box.text = "/clear"
            await pilot.press("enter")
            await until(pilot, lambda: app.asking)
            await pilot.press("s", "enter")
            await until(pilot, lambda: not app.busy and "antiga" not in texts(app))
            box.text = "/clear"
            await pilot.press("enter")
            await until(pilot, lambda: app.asking)
            await pilot.press("ctrl+c")  # cancels the question
            await until(pilot, lambda: not app.busy)
            assert "Interrupted" in texts(app)
            box.text = "/auto"  # automatic mode asks through the screen, not the terminal
            await pilot.press("enter")
            await until(pilot, lambda: app.asking)
            assert "What do you want to research" in texts(app)
            await pilot.press("ctrl+c")
            await until(pilot, lambda: not app.busy and "Pausado" in texts(app))
            box.text = "/quit"
            await pilot.press("enter")
            await pilot.pause(0.5)
            assert not app.is_running

    go(scenario)
    assert chat.COMMANDS
