"""setup, update, version, size of the work and pilot mode."""
import re
import subprocess
import tomllib
from pathlib import Path

from dotenv import dotenv_values

from litsynth import __version__, accounts, project, setup_cmd, update
from litsynth.db import connect
from litsynth.study import flow, guide, protocol, search, workload


def make(**kw):
    base = dict(methods=["mapping"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"],
                queries=[{"source": "openalex", "query": "a"}])
    return protocol.Protocol(**(base | kw))


def test_setup_saves_keys_hidden_and_preserves(tmp_path, monkeypatch):
    env = tmp_path / "real.env"
    env.write_text("# meu arquivo\nSCOPUS=ja-tenho\nELSEVIER_API_KEY=\n")
    link = tmp_path / "env"
    link.symlink_to(env)
    monkeypatch.setenv("LITSYNTH_ENV", str(link))
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    monkeypatch.setattr(accounts, "detect", lambda: {"claude": "ok", "codex": "no-cli", "opencode": "no-login"})
    monkeypatch.setattr(accounts, "status", lambda p: "ok" if p == "claude" else "no-cli")
    monkeypatch.setattr(setup_cmd, "browser", lambda *a: None)
    root = project.init(tmp_path / "p")
    said, asked = [], []

    def ask(prompt):
        asked.append(prompt)
        if "PROXY_" in prompt:
            return "proxy.x:3128" if "PROXY_HOST" in prompt else "joao" if "PROXY_USER" in prompt else ""
        return "s" if "proxy" in prompt else ""

    secrets = {"SEMANTIC_SCHOLAR_API_KEY": "s2-segredo", "PROXY_PASS": "se nha'#\\x"}
    monkeypatch.setattr(setup_cmd.doctor, "run", lambda r, c: [])
    code = setup_cmd.run(root, ask=ask, ask_secret=lambda p: next((v for k, v in secrets.items() if k in p), ""), say=said.append)
    values = dotenv_values(env)
    assert code == 0 and link.is_symlink() and env.stat().st_mode & 0o777 == 0o600 and env.read_text().startswith("# meu arquivo")
    assert values["SCOPUS"] == "ja-tenho" and values["SEMANTIC_SCHOLAR_API_KEY"] == "s2-segredo" and values["PROXY_PASS"] == "se nha'#\\x"
    assert values["PROXY_USER"] == "joao" and not any("Elsevier" in a for a in asked)
    assert not any("s2-segredo" in line or "se nha" in line for line in said)
    assert any("Do you want a third one" in a for a in asked)
    models = tomllib.loads((root / "litsynth.toml").read_text())["models"]
    assert models["candidate"] == "claude:haiku" and models["reviewer"] == "none" and models["browser"] == "qwen3.8-27b"


def test_setup_installs_missing_browser(monkeypatch):
    from litsynth.tools import chrome

    def missing():
        raise RuntimeError("sem chrome")

    monkeypatch.setattr(chrome, "_find_chrome", missing)
    calls = []
    setup_cmd.browser(lambda p: "", lambda s: None, run=lambda args, check: calls.append(args) or subprocess.CompletedProcess(args, 0))
    assert calls[0][-3:] == ["playwright", "install", "chromium"]
    setup_cmd.browser(lambda p: "n", lambda s: None, run=lambda *a, **k: 1 / 0)


def git(d, *args):
    subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)


def test_update(tmp_path, monkeypatch):
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "a.txt").write_text("1")
    (origin / "pyproject.toml").write_text("v1")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "um")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    monkeypatch.setattr(update, "repo", lambda: clone)
    said, ran = [], []
    ok = lambda args, env, check: ran.append(args) or subprocess.CompletedProcess(args, 0)  # noqa: E731
    assert update.update(say=said.append, run=ok) == 0 and "Already up to date." in said
    (origin / "a.txt").write_text("2")
    git(origin, "commit", "-qam", "dois")
    assert update.update(check_only=True, say=said.append, run=ok) == 0 and (clone / "a.txt").read_text() == "1"
    (clone / "a.txt").write_text("local")
    assert update.update(say=said.append, run=ok) == 1 and (clone / "a.txt").read_text() == "local"
    git(clone, "checkout", "-q", "a.txt")
    assert update.update(say=said.append, run=ok) == 0 and (clone / "a.txt").read_text() == "2" and not ran
    (origin / "pyproject.toml").write_text("v2")
    git(origin, "commit", "-qam", "deps")
    git(origin, "tag", "v9.9.9")
    assert update.update(say=said.append, run=ok) == 0 and ran[0][1:4] == ["tool", "install", "--editable"]
    assert "v9.9.9" in update.version()


def test_update_notice_and_chat_command(tmp_path, monkeypatch, capsys):
    from litsynth import chat

    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "a.txt").write_text("1")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "um")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    monkeypatch.setattr(update, "repo", lambda: clone)
    watcher = update.Watcher()
    watcher.look()
    assert watcher.take() is None
    (origin / "a.txt").write_text("2")
    git(origin, "commit", "-qam", "new thing")
    watcher.look()
    notice = watcher.take()
    assert "1 change," in notice and "new thing" in notice and "/update" in notice
    watcher.look()
    assert watcher.take() is None  # said once
    c = chat.Chat(project.init(tmp_path / "p"), {"name": "p", "models": {"advisor": "a", "candidate": "b", "reviewer": "c"}})
    assert chat._handle(c, "/update --check") and not c.restart and (clone / "a.txt").read_text() == "1"
    assert not chat._handle(c, "/update") and c.restart and (clone / "a.txt").read_text() == "2"
    assert "Reopening the chat" in capsys.readouterr().out
    c.restart = False
    assert chat._handle(c, "/update") and not c.restart  # nothing new: the chat stays open


def test_update_check_is_quiet_when_it_fails(tmp_path, monkeypatch):
    (tmp_path / "not-a-clone").mkdir()
    monkeypatch.setattr(update, "repo", lambda: tmp_path / "not-a-clone")
    assert update.pending() is None


def test_same_version_in_package_and_changelog():
    root = Path(__file__).resolve().parents[1]
    assert tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"] == __version__
    assert re.search(rf"^## {re.escape(__version__)}\b", (root / "CHANGELOG.md").read_text(), re.M)


def test_size_of_the_work():
    text = "\n".join(workload.estimate(make(methods=["review"], quality=["a"] * 5, extraction=["b"] * 4), 1000))
    assert "title and abstract screening: 100" in text and "full-text screening: 30 to 30" not in text and "quality scores: 50 to 150" in text
    assert "up to 25 records" in "\n".join(workload.estimate(make(pilot=25), 1000))
    assert "cannot be estimated" in workload.estimate(make(), 0)[0]


def test_pilot_cuts_declares_and_is_not_a_complete_search(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")

    def page(query, pos):
        n = pos or 0
        return [{"title": f"Paper {i}", "year": 2024, "source": "openalex"} for i in range(n, n + 10)], 5000, n + 10

    monkeypatch.setattr(search, "PAGES", {"openalex": page})
    pilot = make(pilot=15, max_per_query=100)
    assert search.run_queries(con, tmp_path / "c", "main", pilot, lambda s: None)["complete_queries"] == 1
    assert len(search.records(con, "main", pilot)) == 15
    assert "PILOT RUN" in flow.write_flow(con, tmp_path, "main", pilot).read_text()
    full = make(max_per_query=100)
    assert not search.runs(con, "main", full) and not search.records(con, "main", full)
    assert search.run_queries(con, tmp_path / "c", "main", full, lambda s: None)["with_problem"] == 1  # above the limit


def test_auto_toggles_pilot_and_shows_size(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    (protocol.folder(tmp_path, "main") / "protocol.json").write_text(make().model_dump_json())
    monkeypatch.setattr(search, "count", lambda q: 800)
    replies, said = iter(["t", "a", "p"]), []
    guide.run(con, tmp_path, {"models": {}}, "main", ask=lambda p: next(replies), say=said.append)
    p = protocol.require(con, "main")
    assert p.pilot == guide.PILOT_SIZE and p.sample_min == guide.PILOT_SAMPLE
    assert any("without asking you to check" in s for s in said) and any("PILOT MODE" in s for s in said)


def test_guided_login_runs_only_what_the_person_accepts(monkeypatch):
    states = iter(["no-login", "ok"])
    monkeypatch.setattr(accounts, "status", lambda p: next(states))
    monkeypatch.setattr(accounts.backends, "find_cli", lambda p: f"/bin/{p}")
    ran = []
    run = lambda args, env, check: ran.append(args) or subprocess.CompletedProcess(args, 0)  # noqa: E731
    # refuses the installer (default is no), then accepts the login (default is yes)
    assert setup_cmd.guide_provider("claude", "no-cli", lambda p: "", lambda s: None, run) == "ok"
    assert ran == [["/bin/claude", "auth", "login"]]


def test_unfinished_setup_is_offered_again(tmp_path, monkeypatch):
    monkeypatch.setenv("LITSYNTH_ENV", str(tmp_path / "env"))
    monkeypatch.setattr(accounts, "detect", lambda: {"claude": "ok", "codex": "ok", "opencode": "ok"})
    monkeypatch.setattr(setup_cmd, "browser", lambda *a: None)
    monkeypatch.setattr(setup_cmd, "embeddings", lambda *a: None)

    def interrupt(prompt):
        raise KeyboardInterrupt

    try:
        setup_cmd.run(None, ask=interrupt, ask_secret=interrupt, say=lambda s: None, first_run=True)
    except KeyboardInterrupt:
        pass
    assert setup_cmd.pending_file().exists()
    assert setup_cmd.run(None, ask=lambda p: "", ask_secret=lambda p: "", say=lambda s: None, first_run=True) == 0
    assert not setup_cmd.pending_file().exists()
