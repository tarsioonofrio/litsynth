import json
import sys

import pytest

from lit_review import backends, llm, obs


def test_parse():
    assert backends.parse("codex:gpt-6-luna@high") == ("codex", "gpt-6-luna", "high")
    assert backends.parse("opencode:opencode-go/deepseek-v4.1-flash") == ("opencode", "opencode-go/deepseek-v4.1-flash", None)
    assert backends.parse("gemma4:26b") == ("local", "gemma4:26b", None)  # ':' de nome local não é provedor
    assert backends.parse("local:qwen") == ("local", "qwen", None)


def test_commands_disable_tools(tmp_path, monkeypatch):
    a, _ = backends.command("claude", "claude", "sonnet", None, "s", "p", tmp_path)
    assert a[a.index("--tools") + 1] == "" and "--safe-mode" in a and "--strict-mcp-config" in a
    monkeypatch.setattr(backends, "_codex_disable", lambda exe: ("--disable", "code_mode_host"))
    a, _ = backends.command("codex", "codex", "m", "high", "s", "p", tmp_path)
    assert "code_mode_host" in a and "read-only" in a and 'model_reasoning_effort="high"' in a
    a, env = backends.command("opencode", "opencode", "x/y", None, "s", "p", tmp_path)
    agent = json.loads((tmp_path / "opencode.json").read_text())["agents"]["litreview"]
    assert agent["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}] and env["XDG_CONFIG_HOME"]


def _fake(tmp_path, monkeypatch, body: str):
    exe = tmp_path / "fake-claude"
    exe.write_text(f"#!{sys.executable}\nimport json, os, sys\n{body}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("LIT_REVIEW_CLAUDE_BIN", str(exe))


def test_run_streams_and_strips_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "nao-deve-chegar")
    _fake(tmp_path, monkeypatch, """
sys.stdin.read()
leak = os.environ.get("ANTHROPIC_API_KEY", "limpo")
print(json.dumps({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": leak}}}))
print(json.dumps({"type": "result", "is_error": False, "result": leak}))""")
    toks = []
    assert llm.chat_stream("claude:x", [{"role": "user", "content": "oi"}], on_token=toks.append) == "limpo"
    assert toks == ["limpo"]


def test_run_failure_keeps_artifact(tmp_path, monkeypatch):
    obs.init(tmp_path, "teste")
    (tmp_path / "lit-review.toml").write_text("")
    _fake(tmp_path, monkeypatch, "sys.stderr.write('not logged in'); sys.exit(1)")
    with pytest.raises(backends.BackendError, match="not logged in"):
        llm.chat("claude:x", [{"role": "user", "content": "oi"}])
    assert list(tmp_path.glob("debug/artifacts/*backend-claude*/stderr.txt"))


def test_repete_so_a_falha_de_partida(monkeypatch):
    import pytest

    from lit_review import backends

    errors = ["Standalone server exited before reporting readiness"]

    def once(*a):
        if errors:
            raise backends.BackendError(errors.pop())
        return "ok"

    monkeypatch.setattr(backends, "_run_once", once)
    monkeypatch.setattr(backends.time, "sleep", lambda s: None)
    assert backends.run("opencode:x", []) == "ok"
    errors.append("sem crédito")
    with pytest.raises(backends.BackendError, match="crédito"):
        backends.run("opencode:x", [])


def test_partidas_do_opencode_sao_escalonadas(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from lit_review import backends

    clock, starts = [100.0], []
    monkeypatch.setattr(backends, "_started", {})
    monkeypatch.setattr(backends.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(backends.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))

    def go(_):
        backends._stagger("opencode")
        starts.append(clock[0])

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(go, range(4)))
    ordered = sorted(starts)
    assert ordered[0] == 100.0 and ordered[-1] >= 109.0
    before = clock[0]
    backends._stagger("claude")
    backends._stagger("codex")
    assert clock[0] == before
