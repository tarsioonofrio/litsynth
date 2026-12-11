"""Full-screen chat interface (Textual): formatted Markdown, history, search. The commands are the same as in chat.py.

The screen runs in the main thread; messages and commands run, one at a time, in a worker thread of their own (with its
SQLite connection). What a command prints goes to the conversation and what it asks becomes a question on the screen.
"""
import contextlib
import ctypes
import io
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.message import Message
from textual.widgets import Input, Markdown, Static, TextArea

from . import backends, chat, names, obs
from .db import connect
from .llm import chat_stream
from .update import Watcher

RECENT = 100  # messages loaded on opening; Ctrl+O brings all
REFRESH = 0.12  # interval (s) between updates of the ongoing answer
_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)?|[\x00-\x08\x0b-\x1f\x7f]")
_FILE = re.compile(r"(?:File I shared|Arquivo que compartilhei): (?P<name>.*?)(?P<cut> \((?:only the beginning|apenas o começo)\))?"
                   r"\. (?:The content|O conteúdo).*?<(?P<tag>file|arquivo) (?P<mark>\w+)>.*?</(?P=tag) (?P=mark)>", re.S)
KEYS = ("Enter sends · Ctrl+J new line · Tab completes · PgUp/PgDn scroll · Ctrl+F search · Ctrl+O full history · "
        "selecting with the mouse copies · Ctrl+Y copies the answer · Ctrl+C interrupts (twice quits)")


def clean(text: str) -> str:
    """Text from models and files is untrusted: no terminal escape sequences."""
    return _CONTROL.sub("", text.replace("\r\n", "\n"))


def shown(text: str) -> str:
    """The content of a shared file shows up summarized (it stays whole in the history sent to the model)."""
    return _FILE.sub(lambda m: f"[shared file: {m['name']}{m['cut'] or ''}]", text)


def clipboard_commands() -> list[list[str]]:
    """Programs of this machine that keep copied text (besides the OSC 52 sequence sent to the terminal)."""
    out = []
    if os.environ.get("TMUX") and shutil.which("tmux"):
        out.append(["tmux", "load-buffer", "-w", "-"])  # tmux buffer; -w passes it on to the terminal if set-clipboard allows
    if sys.platform == "darwin":
        if not os.environ.get("SSH_CONNECTION") and shutil.which("pbcopy"):  # over ssh it would copy on the remote Mac
            out.append(["pbcopy"])
    elif os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        out.append(["wl-copy"])
    elif os.environ.get("DISPLAY", "").startswith(":") and shutil.which("xclip"):  # ":0" = tela local
        out.append(["xclip", "-selection", "clipboard"])
    return out


class Entry(Static):
    """One message of the conversation; `raw` is the text used in search and copy."""

    def __init__(self, role: str, raw: str = ""):
        super().__init__(classes=f"entry {role}")
        self.role, self.raw = role, clean(raw)

    def compose(self) -> ComposeResult:
        if self.role in ("user", "assistant"):
            yield Static("you" if self.role == "user" else "Advisor", classes="who", markup=False)
        if self.role == "assistant":
            yield Markdown(self.raw, open_links=False)  # links come from untrusted text: do not open on click
        else:
            yield Static(shown(self.raw), classes="body", markup=False)

    def set_text(self, raw: str):
        self.raw = clean(raw)
        if self.role == "assistant":
            return self.query_one(Markdown).update(self.raw)
        self.query_one(".body", Static).update(shown(self.raw))
        return None


class Composer(TextArea):
    class Submitted(Message):
        def __init__(self, text: str):
            super().__init__()
            self.text = text

    async def _on_key(self, event) -> None:
        if event.key == "enter":
            event.prevent_default()
            event.stop()
            self.post_message(self.Submitted(self.text))
        elif event.key in ("ctrl+j", "shift+enter"):
            event.prevent_default()
            event.stop()
            self.insert("\n")
        elif event.key == "tab":
            event.prevent_default()
            event.stop()
            self.app.complete()
        else:
            await super()._on_key(event)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self.selected_text.strip():
            self.app.copy(self.selected_text)


class Output(io.TextIOBase):
    """Destination of what a command prints: joins by lines and sends to the screen."""

    encoding = "utf-8"  # some libraries query sys.stdout.encoding

    def __init__(self, app: "ChatApp"):
        self.app, self.pending, self.lock = app, "", threading.Lock()

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        # the redirection applies to the whole process: what the screen itself prints cannot come back to it
        if threading.get_ident() == self.app.ui_thread:
            if s.strip():
                obs.event("tui_ui_print", text=s[:500])
            return len(s)
        self.app.check_cancel()
        with self.lock:
            self.pending += s
            done, newline, self.pending = self.pending.rpartition("\n")
        if newline:
            self.app.ui(self.app.add_output, "\n".join(line.rsplit("\r", 1)[-1] for line in done.split("\n")))
        return len(s)

    def drain(self) -> None:
        with self.lock:
            rest, self.pending = self.pending.rsplit("\r", 1)[-1], ""
        if rest.strip():
            self.app.ui(self.app.add_output, rest)


class TuiChat(chat.Chat):
    """The same chat, writing on the screen."""

    def __init__(self, root: Path, cfg: dict, app: "ChatApp"):
        super().__init__(root, cfg)
        self.app_ = app
        self.ask = app.ask
        self.can_edit = False  # an editor in the middle of the full screen would corrupt it

    def say_advisor(self, text: str) -> None:
        app = self.app_
        app.out.drain()
        self.add("user", text)
        app.ui(app.add_entry, "user", text)
        messages = [{"role": "system", "content": chat._system(self.con, self.cfg, self.root)}] + self.history()
        entry = app.ui(app.add_entry, "assistant", "")
        parts: list[str] = []
        last = [0.0]

        def on_token(t: str) -> None:
            app.check_cancel()
            parts.append(t)
            if time.monotonic() - last[0] >= REFRESH:
                last[0] = time.monotonic()
                app.ui(app.set_status, "answering… (Ctrl+C interrupts)")
                app.ui(app.update_entry, entry, "".join(parts))

        def on_wait(state: str, secs: float) -> None:
            app.check_cancel()
            app.ui(app.set_status, f"{state}… {secs:.0f}s (Ctrl+C cancela)")

        try:
            with backends.no_pause():
                reply = chat_stream(self.model, messages, on_token=on_token, on_wait=on_wait, temperature=0.3)
        except KeyboardInterrupt:
            app.ui(app.update_entry, entry, "".join(parts) + "\n\n*(interrupted; this answer was not saved)*")
            raise
        except Exception as e:  # noqa: BLE001
            obs.error("chat.advisor", e, model=self.model)
            app.ui(app.update_entry, entry, "".join(parts))
            app.ui(app.add_output, f"error talking to the model: {type(e).__name__}: {str(e)[:300]}  (diagnostics: /doctor or /debug)")
            return
        self.add("assistant", reply)
        app.ui(app.update_entry, entry, reply)
        chat.offer(self, reply)


class ChatApp(App):
    CSS = """
    #title { dock: top; height: 1; background: $primary; color: $text; padding: 0 1; }
    #log { height: 1fr; padding: 0 1; }
    .entry { height: auto; margin: 1 0 0 0; }
    .who { text-style: bold; color: $accent; }
    .user .who { color: $success; }
    .user .body { padding: 0 2; }
    .assistant Markdown { margin: 0; padding: 0 2; }
    .system .body { color: $text-muted; }
    .question .body { color: $warning; text-style: bold; }
    .hit { background: $warning 25%; }
    #status { height: 1; color: $warning; padding: 0 1; }
    #suggest { height: auto; max-height: 8; color: $text-muted; padding: 0 1; }
    #search { display: none; }
    #input { height: auto; min-height: 3; max-height: 12; }
    """
    BINDINGS = [
        Binding("ctrl+c", "interrupt", "interromper/sair", priority=True),
        Binding("ctrl+f", "search", "search", priority=True),
        Binding("ctrl+o", "older", "history", priority=True),
        Binding("ctrl+y", "copy_reply", "copy", priority=True),
        Binding("pageup", "scroll(-1)", "up", priority=True),
        Binding("pagedown", "scroll(1)", "down", priority=True),
        Binding("escape", "close_search", "close search"),
    ]
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, root: Path, cfg: dict, first: str | None = None):
        super().__init__()
        self.root, self.cfg, self.first = root, cfg, first
        self.jobs: queue.Queue = queue.Queue()
        self.answers: queue.Queue = queue.Queue()
        self.out = Output(self)
        self.busy = self.asking = self.cancel = False
        self.presses, self.last_press = 0, 0.0
        self.completion: tuple[str, int] | None = None  # (text produced by Tab, index)
        self.base_text = ""
        self.found: list = []
        self.all_loaded = False
        self.worker: threading.Thread | None = None
        self.ui_thread: int | None = None
        self.closing = False
        self.restart = False
        self.watcher = Watcher()

    # ---- layout ----
    def compose(self) -> ComposeResult:
        yield Static(f"litsynth · {self.cfg['name']} · Advisor: {self.cfg['models']['advisor']}", id="title", markup=False)
        yield VerticalScroll(id="log")
        yield Static("", id="suggest", markup=False)
        yield Static("", id="status", markup=False)
        yield Input(placeholder="search in the conversation (Enter: previous; Esc closes)", id="search")
        yield Composer(id="input", soft_wrap=True, show_line_numbers=False, tab_behavior="indent")

    async def on_mount(self) -> None:
        self.ui_thread = threading.get_ident()
        await self.load_history(RECENT)
        self.query_one(Composer).focus()
        self.worker = threading.Thread(target=self.work, daemon=True, name="chat-worker")
        self.worker.start()
        backends.cancel_check = self.check_cancel
        self.watcher.start()
        self.set_interval(2, self.show_update)
        if self.first:
            self.start(self.first)

    async def show_update(self) -> None:
        if not self.busy and (notice := self.watcher.take()):
            await self.add_entry("system", notice)

    async def load_history(self, limit: int | None) -> None:
        log = self.query_one("#log", VerticalScroll)
        await log.remove_children()
        con = connect(names.database(self.root))
        try:
            total = con.execute("SELECT count(*) FROM chat").fetchone()[0]
            rows = con.execute("SELECT role, content FROM chat ORDER BY id DESC LIMIT ?", (limit or -1,)).fetchall()
        finally:
            con.close()
        hidden = total - len(rows)
        self.all_loaded = not hidden
        note = f"{hidden} older messages: Ctrl+O\n" if hidden else ""
        entries = [Entry("system", f"{note}{KEYS}\nType /auto to research (it conducts everything) or /help for the commands.")]
        entries += [Entry(r["role"], r["content"]) for r in reversed(rows)]
        await log.mount_all(entries)
        log.scroll_end(animate=False)

    # ---- calls from the worker thread to the screen ----
    def ui(self, fn, *args):
        if self.closing:
            raise KeyboardInterrupt
        return self.call_from_thread(fn, *args)

    async def add_entry(self, role: str, text: str) -> Entry:
        log = self.query_one("#log", VerticalScroll)
        follow = log.scroll_offset.y >= log.max_scroll_y - 2
        entry = Entry(role, text)
        await log.mount(entry)
        if follow or role == "user":
            log.scroll_end(animate=False)
        return entry

    async def add_output(self, text: str) -> None:
        """Joins the continuous output of a command into one block."""
        log = self.query_one("#log", VerticalScroll)
        last = log.children[-1] if log.children else None
        if isinstance(last, Entry) and last.role == "system" and getattr(last, "stream", False):
            follow = log.scroll_offset.y >= log.max_scroll_y - 2
            last.set_text(last.raw + "\n" + clean(text))
            if follow:
                self.call_after_refresh(log.scroll_end, animate=False)
            return
        entry = await self.add_entry("system", text)
        entry.stream = True

    async def update_entry(self, entry: Entry, text: str) -> None:
        log = self.query_one("#log", VerticalScroll)
        follow = log.scroll_offset.y >= log.max_scroll_y - 2
        await entry.set_text(text)
        if follow:
            log.scroll_end(animate=False)

    def set_status(self, text: str) -> None:
        self.query_one("#status", Static).update(text)

    async def show_question(self, prompt: str) -> None:
        self.asking = True
        await self.add_entry("question", prompt.rstrip())
        self.query_one("#log", VerticalScroll).scroll_end(animate=False)
        self.set_status("waiting for your answer (Enter sends; Ctrl+C cancels)")

    async def finished(self, command: str, completed: bool = True) -> None:
        self.busy = self.asking = self.cancel = False
        self.presses = 0
        self.set_status("")
        if command.startswith("/clear") and completed and not self.history_size():
            await self.load_history(RECENT)
        elif command.startswith(("/plan", "/show")):  # plans are Markdown
            log = self.query_one("#log", VerticalScroll)
            for entry in [e for e in log.children if isinstance(e, Entry) and getattr(e, "stream", False)][-1:]:
                start = entry.raw.find("# ")
                if start >= 0:
                    await log.mount(Entry("assistant", entry.raw[start:]), after=entry)
                    await entry.set_text(entry.raw[:start]) if entry.raw[:start].strip() else await entry.remove()
                    log.scroll_end(animate=False)

    def history_size(self) -> int:
        con = connect(names.database(self.root))
        try:
            return con.execute("SELECT count(*) FROM chat").fetchone()[0]
        finally:
            con.close()

    # ---- worker thread ----
    def check_cancel(self) -> None:
        if (self.cancel or self.closing) and threading.current_thread() is self.worker:
            self.cancel = False  # one interruption per request
            raise KeyboardInterrupt

    def ask(self, prompt: str = "") -> str:
        self.out.drain()
        while not self.answers.empty():
            self.answers.get_nowait()
        self.ui(self.show_question, prompt)
        while True:
            self.check_cancel()
            try:
                got = self.answers.get(timeout=0.1)
            except queue.Empty:
                continue
            self.ui(self.add_entry, "user", got or "(Enter)")
            self.ui(self.set_status, "working… (Ctrl+C interrupts)")
            return got

    def work(self) -> None:
        engine = None
        while True:
            line = self.jobs.get()
            if line is None:
                return
            completed = False
            try:
                with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.out):
                    engine = engine or TuiChat(self.root, self.cfg, self)
                    if line.startswith("/"):
                        self.ui(self.add_entry, "user", line)
                        keep = chat._handle(engine, line)
                    else:
                        keep = True
                        engine.say_advisor(line)
                    self.out.drain()
                completed = True
                if not keep:
                    self.restart = engine.restart
                    self.call_from_thread(self.exit)
                    return
            except KeyboardInterrupt:
                if self.closing:
                    return
                self.call_from_thread(self.add_output, "Interrupted.")
            except Exception as e:  # noqa: BLE001  (the screen stays up)
                obs.error("tui.job", e, command=line[:200])
                if not self.closing:
                    self.call_from_thread(self.add_output, f"error: {type(e).__name__}: {e}  (diagnostic package: /debug)")
            if not self.closing:
                self.call_from_thread(self.finished, line, completed)

    # ---- entrada ----
    def start(self, text: str) -> None:
        self.busy, self.cancel, self.presses = True, False, 0
        self.set_status("working… (Ctrl+C interrupts)")
        self.jobs.put(text)

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        box = self.query_one(Composer)
        text = event.text.strip()
        if self.asking:
            self.asking = False
            box.text = ""
            self.answers.put(text)
            return
        if not text:
            return
        if self.busy:
            self.notify("Wait until it finishes (or Ctrl+C to interrupt); your text stays in the box.")
            return
        box.text = ""
        self.start(text)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        text = event.text_area.text
        if self.completion and text == self.completion[0]:
            return
        self.completion, self.base_text = None, text
        self.show_suggestions(chat.suggestions(text), None)

    def show_suggestions(self, items: list, current: int | None) -> None:
        start = 0 if current is None else max(0, current - 6)
        lines = [f"{'›' if i == current else ' '} {text}  —  {help_}" for i, (text, _, help_) in enumerate(items)][start:start + 7]
        if len(items) > start + 7:
            lines.append(f"  … {len(items) - start - 7} more")
        self.query_one("#suggest", Static).update("\n".join(lines))

    def complete(self) -> None:
        """Tab: applies the next suggestion for what was typed."""
        box = self.query_one(Composer)
        items = chat.suggestions(self.base_text)
        if not items:
            return
        index = (self.completion[1] + 1) % len(items) if self.completion and box.text == self.completion[0] else 0
        value, length, _ = items[index]
        new = self.base_text[: len(self.base_text) - length] + value
        self.completion = (new, index)
        box.text = new
        box.move_cursor(box.document.end)
        self.show_suggestions(items, index)

    # ---- actions ----
    def action_interrupt(self) -> None:
        now = time.monotonic()
        if self.busy:
            self.presses += 1
            if self.presses == 1:
                self.cancel = True
                self.set_status("interrupting… (Ctrl+C again forces it)")
            elif self.presses == 2 and self.worker and self.worker.is_alive():
                ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(self.worker.ident), ctypes.py_object(KeyboardInterrupt))
                self.set_status("forcing the interruption… (Ctrl+C again quits)")
            else:
                self.quit_now()
            return
        if now - self.last_press < 2:
            self.quit_now()
            return
        self.last_press = now
        self.query_one(Composer).text = ""
        self.notify("Ctrl+C again to quit.", timeout=2)

    def quit_now(self) -> None:
        self.closing = True  # the worker thread closes whatever it is doing (including programs it opened)
        self.exit()

    def action_scroll(self, direction: int) -> None:
        log = self.query_one("#log", VerticalScroll)
        log.scroll_page_up(animate=False) if direction < 0 else log.scroll_page_down(animate=False)

    async def action_older(self) -> None:
        if self.busy:
            self.notify("Available when the command finishes.")
            return
        await self.load_history(None)

    def action_search(self) -> None:
        box = self.query_one("#search", Input)
        box.display = True
        box.value, self.found = "", []
        box.focus()

    def action_close_search(self) -> None:
        self.query_one("#search", Input).display = False
        self.query(".hit").remove_class("hit")
        self.query_one(Composer).focus()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        term = event.value.strip().lower()
        if not term:
            return
        if not self.found or self.found[0] != term:
            if not self.busy and not self.all_loaded:
                await self.load_history(None)
            hits = [e for e in self.query(Entry) if term in shown(e.raw).lower() and not e.raw.startswith(KEYS[:12])]
            self.found = [term, hits, len(hits)]
        hits = self.found[1]
        if not hits:
            self.notify(f"Nothing with “{event.value}”.")
            return
        self.found[2] = (self.found[2] - 1) % len(hits)  # starts at the most recent and goes back in time
        self.query(".hit").remove_class("hit")
        target = hits[self.found[2]]
        target.add_class("hit")
        log = self.query_one("#log", VerticalScroll)
        # after the redraw: right after reloading the history the positions do not exist yet
        self.call_after_refresh(log.scroll_to_widget, target, animate=False, top=True, force=True)
        self.set_status(f"{self.found[2] + 1}/{len(hits)} for “{event.value}”")

    def copy(self, text: str, what: str = "") -> None:
        """Copies through the terminal (OSC 52) and the available local programs, as the terminal did when selecting."""
        self.copy_to_clipboard(text)
        for command in clipboard_commands():
            try:
                # wl-copy and xclip stay in the background serving the text: the output cannot be captured
                subprocess.run(command, input=text.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=3, check=True)
            except (OSError, subprocess.SubprocessError) as e:
                obs.error("tui.copy", e, command=command[0])
        self.notify(what or f"{len(text)} caracteres copiados.", timeout=2)

    def on_text_selected(self, event: events.TextSelected) -> None:
        text = self.screen.get_selected_text()
        if text and text.strip():
            self.copy(text)

    def action_copy_reply(self) -> None:
        replies = [e for e in self.query(Entry) if e.role == "assistant" and e.raw.strip()]
        if not replies:
            self.notify("There is no answer to copy yet.")
            return
        self.copy(replies[-1].raw, "Answer copied.")

    def on_unmount(self) -> None:
        self.closing = True
        self.jobs.put(None)


def run(root: Path, cfg: dict, first: str | None = None) -> bool:
    """True when the chat must be opened again (after /update)."""
    app = ChatApp(root, cfg, first)
    try:
        app.run()
    finally:
        app.closing = True
        app.jobs.put(None)
        if app.worker:  # gives time to close what the command opened
            app.worker.join(timeout=5)
    app.watcher.stopped.set()
    if not app.restart:
        print("bye.")
    return app.restart
