"""Modelos hosted pelos CLIs oficiais (assinaturas do usuário): `claude -p`, `codex exec` e `opencode run`.

Especificação do modelo no lit-review.toml: "provedor:modelo[@esforço]". Sem prefixo conhecido = endpoint local OpenAI-compatível.
Aqui o CLI é só um "texto entra, texto sai": sem ferramentas, memórias, hooks, MCPs ou instruções do usuário, numa pasta vazia,
porque o prompt contém texto NÃO CONFIÁVEL (abstracts e PDFs). `temperature` não é suportado por esses CLIs.
"""
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

from . import obs, record

PROVIDERS = ("claude", "codex", "opencode")
FALLBACK_DIRS = ("~/.local/bin", "~/.opencode/bin")
# credenciais que os CLIs não precisam ver; chaves de API são removidas para o uso cair na assinatura, não em cobrança por token
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "PROXY_USER", "PROXY_PASS",
             "PUCRS_USER", "PUCRS_PASS", "ELSEVIER_API_KEY", "SCOPUS", "SEMANTIC_SCHOLAR_API_KEY", "SEMANTIC_SCHOLAR")
TIMEOUT = 1800
# cada `opencode run --standalone` abre o mesmo banco SQLite; partidas simultâneas davam "database is locked"
STAGGER = {"opencode": 3.0}  # intervalo mínimo (s) entre partidas; depois de iniciadas, as chamadas seguem em paralelo
_starting = threading.Lock()
_started: dict[str, float] = {}


class BackendError(RuntimeError):
    pass


def parse(spec: str) -> tuple[str, str, str | None]:
    """"codex:gpt-6-luna@high" -> ("codex", "gpt-6-luna", "high"); "gemma4:26b" -> ("local", "gemma4:26b", None)."""
    head, sep, rest = spec.partition(":")
    if sep and head in PROVIDERS:
        model, _, effort = rest.partition("@")
        return head, model, effort or None
    return "local", spec.removeprefix("local:"), None


def find_cli(name: str) -> str | None:
    env = os.environ.get(f"LIT_REVIEW_{name.upper()}_BIN")
    if env:
        return env if Path(env).exists() else None
    if p := shutil.which(name):
        return p
    return next((str(c) for d in FALLBACK_DIRS if (c := Path(d).expanduser() / name).exists()), None)


@lru_cache
def _codex_disable(exe: str) -> tuple[str, ...]:
    """Desliga todas as features ativas do Codex (inclui code_mode_host: sem ele as ferramentas de execução falham fechadas)."""
    r = subprocess.run([exe, "features", "list"], capture_output=True, text=True, timeout=60)
    on = [p[0] for line in r.stdout.splitlines() if (p := line.split()) and p[-1] == "true"]
    if r.returncode or "code_mode_host" not in on:
        raise BackendError("não consegui garantir o Codex sem ferramentas (`codex features list` mudou?); use outro provedor")
    return tuple(a for f in on for a in ("--disable", f))


@lru_cache
def cli_version(exe: str) -> str | None:
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        obs.error("llm.cli_version", e, exe=exe)
        return None
    lines = r.stdout.strip().splitlines()
    return f"{Path(exe).name} {lines[0][:100]}" if r.returncode == 0 and lines else None


def reported_model(d: dict) -> str | None:
    """Nome exato do modelo, quando o evento do CLI o informa."""
    event = d.get("event") if isinstance(d.get("event"), dict) else {}
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    name = d.get("model") or message.get("model")
    return name if isinstance(name, str) else None


def split_messages(messages: list[dict]) -> tuple[str, str]:
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [m for m in messages if m["role"] != "system"]
    if len(turns) == 1:
        return system, turns[0]["content"]
    convo = "\n\n".join(f"### {'USUÁRIO' if m['role'] == 'user' else 'ASSISTENTE (você)'}\n{m['content']}" for m in turns)
    return system, f"Conversa até aqui. Responda apenas à última mensagem do usuário.\n\n{convo}"


def command(provider: str, exe: str, model: str, effort: str | None, system: str, prompt: str, work: Path) -> tuple[list[str], dict]:
    """(argv, variáveis extras). O prompt vai sempre pela entrada padrão."""
    system = system or "Responda somente com o texto pedido."
    if provider == "claude":
        args = [exe, "-p", "--model", model, "--system-prompt", system, "--tools", "", "--safe-mode", "--strict-mcp-config",
                "--no-session-persistence", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        return args + (["--effort", effort] if effort else []), {}
    if provider == "codex":
        args = [exe, "exec", *_codex_disable(exe), "-c", 'web_search="disabled"', "-c", f"developer_instructions={json.dumps(system)}",
                "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check", "-s", "read-only",
                "-C", str(work), "-m", model, "--json"]
        return args + (["-c", f'model_reasoning_effort="{effort}"'] if effort else []) + ["-"], {}
    cfg = {"$schema": "https://opencode.ai/config.json", "agents": {"litreview": {
        "mode": "primary", "system": system, "permissions": [{"action": "*", "resource": "*", "effect": "deny"}]}}}
    (work / "opencode.json").write_text(json.dumps(cfg, ensure_ascii=False))
    (work / "xdg").mkdir(exist_ok=True)  # config global vazia: sem AGENTS.md, memórias ou plugins do usuário
    ref = f"{model}#{effort}" if effort else model
    return [exe, "run", "--standalone", "--model", ref, "--agent", "litreview", "--format", "json"], {"XDG_CONFIG_HOME": str(work / "xdg")}


def parse_line(provider: str, d: dict) -> tuple[str, str]:
    """Evento JSON do CLI -> (tipo, texto); tipo: delta | text | final | think | error | ''."""
    t = d.get("type", "")
    if provider == "claude":
        if t == "stream_event":
            delta = d.get("event", {}).get("delta", {})
            if delta.get("type") == "text_delta":
                return "delta", delta.get("text", "")
            return ("think", "") if delta.get("type") == "thinking_delta" else ("", "")
        if t == "result":
            return ("error" if d.get("is_error") else "final"), str(d.get("result") or d.get("subtype") or "")
    elif provider == "codex":
        item = d.get("item", {})
        if t == "item.completed" and item.get("type") == "agent_message":
            return "final", item.get("text", "")  # a última mensagem do agente é a resposta
        if t in ("turn.failed", "error"):
            return "error", json.dumps(d.get("error") or d.get("message") or d, ensure_ascii=False)
    else:
        if t == "text":
            return "text", d.get("part", {}).get("text", "")
        if t == "error":
            return "error", json.dumps(d.get("error") or d, ensure_ascii=False)
    return "", ""


# falhas passageiras vistas no opencode: o servidor local não sobe com várias chamadas ao mesmo tempo, ou o provedor corta o
# fluxo no meio. A resposta é descartada inteira, então repetir é seguro.
TRANSIENT = ("exited before reporting readiness", "stream ended without finish_reason")
RETRY_WAITS = (3, 10)


def _stagger(provider: str) -> None:
    """Espera a vez de partir (vale entre as threads deste processo)."""
    gap = STAGGER.get(provider)
    if not gap:
        return
    with _starting:
        if provider in _started:
            wait = _started[provider] + gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        _started[provider] = time.monotonic()


def run(spec: str, messages: list[dict], on_token=None, on_wait=None) -> str:
    for wait in (*RETRY_WAITS, None):
        try:
            return _run_once(spec, messages, on_token, on_wait)
        except BackendError as e:
            if wait is None or not any(t in str(e) for t in TRANSIENT):
                raise
            obs.event("llm_backend_retry", model=spec, wait=wait)
            time.sleep(wait)


def _run_once(spec: str, messages: list[dict], on_token=None, on_wait=None) -> str:
    provider, model, effort = parse(spec)
    exe = find_cli(provider)
    if not exe:
        raise BackendError(f"CLI '{provider}' não encontrado (instale, faça login ou defina LIT_REVIEW_{provider.upper()}_BIN)")
    system, prompt = split_messages(messages)
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV and not k.startswith("CLAUDECODE")}
    env.setdefault("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "64000")  # o Advisor pode reescrever o documento inteiro
    t0 = time.time()
    raw: list[str] = []
    streamed, texts, final, errors = [], [], None, []
    reported: set[str] = set()
    if record.active():
        record.note(effort=effort, cli=cli_version(exe))
    with tempfile.TemporaryDirectory(prefix="lit-review-llm-") as tmp:
        work = Path(tmp)
        args, extra = command(provider, exe, model, effort, system, prompt, work)
        (work / "prompt.txt").write_text(prompt)
        with open(work / "prompt.txt") as stdin, open(work / "stderr.txt", "w+") as err:
            # grupo de processos próprio: Ctrl+C chega só aqui, e o finally encerra o CLI e os filhos dele
            _stagger(provider)
            t0 = time.time()  # a espera na fila de partida não conta no tempo limite
            p = subprocess.Popen(args, cwd=work, env=env | extra | {"PWD": str(work)}, stdin=stdin, stdout=subprocess.PIPE, stderr=err, text=True,
                                 start_new_session=True)
            lines: queue.Queue = queue.Queue()
            threading.Thread(target=lambda: ([lines.put(x) for x in p.stdout], lines.put(None)), daemon=True).start()
            state = "aguardando o modelo"
            try:
                while True:
                    if time.time() - t0 > TIMEOUT:
                        errors.append(f"tempo limite de {TIMEOUT}s")
                        break
                    try:
                        line = lines.get(timeout=1)
                    except queue.Empty:
                        if on_wait and not streamed:
                            on_wait(state, time.time() - t0)
                        continue
                    if line is None:
                        p.wait(timeout=30)
                        break
                    raw.append(line)
                    try:
                        d = json.loads(line)
                        kind, text = parse_line(provider, d)
                        if name := reported_model(d):
                            reported.add(name)
                    except (json.JSONDecodeError, AttributeError):
                        continue
                    if kind == "delta" and text:
                        streamed.append(text)
                        if on_token:
                            on_token(text)
                    elif kind == "text":
                        texts.append(text)
                    elif kind == "final":
                        final = text
                    elif kind == "think":
                        state = "pensando"
                    elif kind == "error":
                        errors.append(text)
            finally:
                if p.poll() is None:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    p.wait()
            err.seek(0)
            stderr = err.read()
    out = (final if final is not None else "".join(texts) or "".join(streamed))
    out = re.sub(r"<budget:token_budget>.*?</budget:token_budget>", "", out, flags=re.S).strip()  # resíduo visto no opencode
    secs = round(time.time() - t0, 2)
    if reported:
        record.note(model_reported=sorted(reported))
    # o Codex emite itens de erro não fatais; só falham a chamada se não houver resposta ou o processo sair com erro
    failed = not out or p.returncode != 0 or (provider != "codex" and errors)
    if failed:
        exc = BackendError(f"{provider}:{model} falhou (código {p.returncode}): " + ((" | ".join(errors) or stderr.strip()[-600:]) or "resposta vazia")[:800])
        art = obs.capture(f"backend-{provider}", {"stdout.jsonl": "".join(raw)[-200_000:], "stderr.txt": stderr[-50_000:],
                                                  "system.txt": system, "prompt.txt": prompt[-100_000:]})
        obs.error("llm.backend", exc, provider=provider, model=model, effort=effort, secs=secs, artifact=str(art))
        raise exc
    if on_token and not streamed:
        on_token(out)
    obs.event("llm_backend", provider=provider, model=model, effort=effort, secs=secs, prompt_chars=len(system) + len(prompt),
              resp_chars=len(out))
    return out
