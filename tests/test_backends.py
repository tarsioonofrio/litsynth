import json
import os
import sys
import time

import pytest

from litsynth import backends, llm, obs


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
    agent = json.loads((tmp_path / "opencode.json").read_text())["agents"]["litsynth"]
    assert agent["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}] and env["XDG_CONFIG_HOME"]


def _fake(tmp_path, monkeypatch, body: str):
    exe = tmp_path / "fake-claude"
    exe.write_text(f"#!{sys.executable}\nimport json, os, sys\n{body}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("LITSYNTH_CLAUDE_BIN", str(exe))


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
    (tmp_path / "litsynth.toml").write_text("")
    _fake(tmp_path, monkeypatch, "sys.stderr.write('not logged in'); sys.exit(1)")
    with pytest.raises(backends.BackendError, match="not logged in"):
        llm.chat("claude:x", [{"role": "user", "content": "oi"}])
    assert list(tmp_path.glob("debug/artifacts/*backend-claude*/stderr.txt"))


def test_repete_so_a_falha_de_partida(monkeypatch):
    import pytest

    from litsynth import backends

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

    from litsynth import backends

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


# ---------------------------------------------------------------- cota do Claude

@pytest.fixture
def cota(monkeypatch):
    """Estado limpo e relógio falso: esperar não demora."""
    clock = [1000.0]
    monkeypatch.setattr(backends, "_quota", {"max": 0.8, "used": 0.0, "resets": 0.0, "week": 0.0, "announced": 0.0})
    monkeypatch.setattr(backends.time, "time", lambda: clock[0])
    monkeypatch.setattr(backends.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(backends, "cancel_check", None)
    return clock


def _event(status="allowed", used=0.5, resets=5000, kind="five_hour"):
    return {"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": resets, "rateLimitType": kind,
        "unifiedWindows": {"five_hour": {"utilization": used, "resetsAt": resets}, "seven_day": {"utilization": 0.4}}}}


def _answer(tmp_path, monkeypatch, event):
    _fake(tmp_path, monkeypatch, f"""sys.stdin.read()
print({json.dumps(json.dumps(event))})
print(json.dumps({{"type": "result", "is_error": False, "result": "ok"}}))""")


def test_espera_a_renovacao_quando_passa_do_limite(tmp_path, monkeypatch, cota, capsys):
    _answer(tmp_path, monkeypatch, _event(used=0.85))
    assert backends.run("claude:x", [{"role": "user", "content": "oi"}]) == "ok" and cota[0] == 1000
    states = []
    assert backends.run("claude:x", [{"role": "user", "content": "oi"}], on_wait=lambda s, t: states.append(s)) == "ok"
    assert cota[0] >= 5000 + backends.RESET_MARGIN and "paused by the quota" in states[0]
    assert capsys.readouterr().out.count("paused until") == 1


def test_chat_nao_segura_e_outro_provedor_nao_espera(tmp_path, monkeypatch, cota):
    backends._note_quota(_event(used=0.95)["rate_limit_info"])
    _answer(tmp_path, monkeypatch, _event(used=0.96))
    with backends.no_pause():
        assert backends.run("claude:x", [{"role": "user", "content": "oi"}]) == "ok"
    monkeypatch.setattr(backends, "_run_once", lambda *a: "codex")
    assert backends.run("codex:x", []) == "codex" and cota[0] == 1000


def test_janela_esgotada_repete_depois_da_renovacao(monkeypatch, cota):
    calls = []

    def once(*a):
        calls.append(cota[0])
        if len(calls) == 1:
            backends._note_quota(_event("rejected", 1.0)["rate_limit_info"])
            raise backends._LimitReached("You've hit your 5-hour limit")
        return "ok"

    monkeypatch.setattr(backends, "_run_once", once)
    backends.set_quota(100)
    assert backends.run("claude:x", []) == "ok" and calls[1] >= 5000 + backends.RESET_MARGIN


@pytest.mark.parametrize("kind, error", [("five_hour", backends._LimitReached), ("seven_day", backends.QuotaExhausted)])
def test_recusa_por_cota_vira_erro_proprio(tmp_path, monkeypatch, cota, kind, error):
    _fake(tmp_path, monkeypatch, f"""sys.stdin.read()
print({json.dumps(json.dumps(_event("rejected", 1.0, 5000, kind)))})
print(json.dumps({{"type": "result", "is_error": True, "result": "limit"}}))
sys.exit(1)""")
    with pytest.raises(error):
        backends._run_once("claude:x", [{"role": "user", "content": "oi"}])


def test_interromper_acorda_quem_espera(cota, monkeypatch):
    backends._note_quota(_event(used=0.9, resets=10**9)["rate_limit_info"])

    def stop():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        with backends.pool(2) as pool:
            waiting = pool.submit(backends._wait_for_quota)
            monkeypatch.setattr(backends, "cancel_check", None)
            stop()
    assert "interrupted" in str(waiting.exception()) and not backends._stop.is_set()


def test_semana_esgotada_para_a_etapa():
    from litsynth.study.screen import _parallel

    def work(_):
        raise backends.QuotaExhausted("a cota semanal do Claude acabou")

    with pytest.raises(SystemExit, match="semanal"):
        _parallel(list(range(8)), work, lambda *a: None, lambda s: None, "x", 2)


def test_limite_vem_do_projeto(tmp_path, monkeypatch, cota):
    from litsynth import project

    root = project.init(tmp_path / "p")
    assert "five_hour = 80" in (root / "litsynth.toml").read_text()
    (root / "litsynth.toml").write_text((root / "litsynth.toml").read_text().replace("five_hour = 80", "five_hour = 60"))
    project.load(root)
    assert backends._quota["max"] == 0.6
    with pytest.raises(SystemExit):
        backends.set_quota(0)


def test_uso_do_codex_vem_do_proprio_programa(tmp_path, monkeypatch):
    exe = tmp_path / "fake-codex"
    exe.write_text(f"""#!{sys.executable}
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" in m:
        result = {{"rateLimits": {{"primary": {{"usedPercent": 6, "resetsAt": 123}}}}}} if m["id"] == 2 else {{}}
        print(json.dumps({{"id": m["id"], "result": result}}), flush=True)
""")
    exe.chmod(0o755)
    monkeypatch.setenv("LITSYNTH_CODEX_BIN", str(exe))
    assert CODEX_USAGE(timeout=10) == (0.06, 123.0)
    exe.write_text(f"#!{sys.executable}\nprint('nada')")
    assert CODEX_USAGE(timeout=3) is None


CODEX_USAGE = backends.codex_usage  # guardada antes de o conftest trocá-la


@pytest.fixture
def outros(cota, monkeypatch):
    clean = {k: dict.fromkeys(("used", "resets", "announced", "checked", "forced", "since"), 0.0) for k in ("codex", "opencode")}
    monkeypatch.setattr(backends, "_others", clean)
    return cota


def test_codex_pausa_no_limite_pelo_uso_informado(outros, monkeypatch):
    monkeypatch.setattr(backends, "codex_usage", lambda *a: (0.85, 3000.0) if outros[0] < 3000 else (0.0, 20000.0))
    monkeypatch.setattr(backends, "_run_once", lambda *a: "ok")
    assert backends.run("codex:x", []) == "ok" and outros[0] >= 3000  # a nova consulta já mostra a janela renovada
    at = outros[0]
    assert backends.run("opencode:x", []) == "ok" and outros[0] == at


def test_horario_de_volta_do_codex():
    got = backends.retry_time("You've hit your usage limit. ... try again at Dec 1st, 2026 12:17 AM.")
    assert time.localtime(got)[:5] == (2026, 12, 1, 0, 17)
    assert 7000 < backends.retry_time("try again in 2 hours 5 minutes") - time.time() < 7600
    assert backends.retry_time("usage limit") == 0


def test_recusa_do_codex_espera_ou_para(outros, monkeypatch):
    monkeypatch.setattr(backends, "retry_time", lambda m: outros[0] + 1200)
    assert isinstance(backends._refusal("codex", "You've hit your usage limit"), backends._LimitReached)
    assert backends._others["codex"]["resets"] == outros[0] + 1200
    monkeypatch.setattr(backends, "retry_time", lambda m: outros[0] + 3 * 86400)
    stop = backends._refusal("codex", "You've hit your usage limit")
    assert isinstance(stop, backends.QuotaExhausted) and "only comes back on" in str(stop)
    assert backends._refusal("codex", "stream disconnected") is None


def test_opencode_tenta_de_novo_e_desiste_depois_do_prazo(tmp_path, outros, monkeypatch):
    error = ('{"type":"error","error":{"type":"provider.quota","message":"Insufficient balance. Top up at '
             'https://opencode.ai/console/wrk_secreto","status":402}}')
    _fake(tmp_path, monkeypatch, f"""sys.stdin.read()
print({json.dumps(error)})
sys.exit(1)""")
    monkeypatch.setenv("LITSYNTH_OPENCODE_BIN", os.environ["LITSYNTH_CLAUDE_BIN"])
    monkeypatch.setitem(backends.STAGGER, "opencode", 0.0)
    tries = []
    real = backends._run_once

    def counted(*a):
        tries.append(outros[0])
        return real(*a)

    monkeypatch.setattr(backends, "_run_once", counted)
    with pytest.raises(backends.QuotaExhausted) as e:
        backends.run("opencode:m", [{"role": "user", "content": "oi"}])
    gaps = {round(b - a) for a, b in zip(tries, tries[1:])}
    assert len(tries) > 20 and min(gaps) >= backends.PROBE and tries[-1] - tries[0] >= backends.GIVE_UP
    assert "wrk_secreto" not in str(e.value)
    with backends.no_pause(), pytest.raises(backends._LimitReached):
        backends._others["opencode"]["since"] = 0.0
        backends.run("opencode:m", [{"role": "user", "content": "oi"}])
