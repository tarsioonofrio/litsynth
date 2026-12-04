"""Modelos hosted pelos CLIs oficiais (assinaturas do usuário): `claude -p`, `codex exec` e `opencode run`.

Especificação do modelo no litsynth.toml: "provedor:modelo[@esforço]". Sem prefixo conhecido = endpoint local OpenAI-compatível.
A cota de 5 h do Claude é respeitada: o CLI informa em cada chamada quanto da janela foi usado, e as chamadas seguintes esperam
a renovação quando passa do limite ([quota] no litsynth.toml).

Aqui o CLI é só um "texto entra, texto sai": sem ferramentas, memórias, hooks, MCPs ou instruções do usuário, numa pasta vazia,
porque o prompt contém texto NÃO CONFIÁVEL (abstracts e PDFs). `temperature` não é suportado por esses CLIs.
"""
import contextlib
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
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import lru_cache
from pathlib import Path

from . import names, obs, record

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


class QuotaExhausted(BackendError):
    """A cota semanal acabou: não adianta esperar nem tentar as próximas chamadas."""


class _LimitReached(BackendError):
    """A janela de 5 h acabou durante a chamada: dá para esperar e repetir."""


# ---------------------------------------------------------------- cota das assinaturas

NO_REVIEWER = "none"  # [models] reviewer: sem segundo avaliador (escolha da pessoa, declarada nos relatórios)


def checker(models: dict) -> str:
    """Quem confere citações e parágrafos: o Reviewer ou, sem ele, o Advisor. Aceita {"B", "C"} ou os nomes dos papéis."""
    reviewer = models.get("B", models.get("reviewer"))
    return reviewer if reviewer != NO_REVIEWER else models.get("C", models.get("advisor"))


QUOTA_DEFAULT = 80  # % da janela de 5 h a partir do qual as chamadas esperam; a sobra fica para o resto do seu uso
RESET_MARGIN = 60  # segundos depois do horário informado de renovação
_quota = {"max": QUOTA_DEFAULT / 100, "used": 0.0, "resets": 0.0, "week": 0.0, "announced": 0.0}
_quota_lock = threading.Lock()
# Codex: o uso é perguntado ao próprio CLI. OpenCode Go: só se sabe pela recusa, que não diz quando a cota volta
_others = {"codex": {"used": 0.0, "resets": 0.0, "announced": 0.0, "checked": 0.0, "forced": 0.0, "since": 0.0},
           "opencode": {"used": 0.0, "resets": 0.0, "announced": 0.0, "checked": 0.0, "forced": 0.0, "since": 0.0}}
LABELS = {"claude": "Claude", "codex": "Codex", "opencode": "OpenCode Go"}
CHECK_EVERY = 60  # segundos entre perguntas de uso ao Codex
PROBE = 900  # sem horário de volta: nova tentativa depois disto
LONG = 5 * 3600 + 900  # volta mais distante que isto não é a janela de 5 h (semana ou mês): para em vez de esperar
GIVE_UP = 5.5 * 3600  # sem horário de volta, desiste depois disto
_stop = threading.Event()  # interrupção: acorda quem está esperando a cota dentro de um grupo de chamadas em paralelo
_local = threading.local()
cancel_check = None  # a tela põe aqui a função que levanta KeyboardInterrupt quando a pessoa pede para parar


def set_quota(percent) -> None:
    """Limite da janela de 5 h; 100 = só parar quando acabar."""
    if not isinstance(percent, (int, float)) or not 0 < percent <= 100:
        raise SystemExit("litsynth: [quota] five_hour no litsynth.toml deve ser um número entre 1 e 100")
    _quota["max"] = percent / 100


@contextlib.contextmanager
def no_pause():
    """Chamadas em que a pessoa está esperando a resposta (chat, doctor): não seguram pelo limite; se acabou, dizem."""
    previous = getattr(_local, "no_pause", False)
    _local.no_pause = True
    try:
        yield
    finally:
        _local.no_pause = previous


def poll() -> None:
    if cancel_check:
        cancel_check()


@contextlib.contextmanager
def pool(workers: int):
    """Grupo de chamadas em paralelo que continua interrompível mesmo com chamadas paradas esperando a cota."""
    ex = ThreadPoolExecutor(max_workers=workers)
    try:
        yield ex
    except BaseException:
        _stop.set()
        ex.shutdown(wait=True, cancel_futures=True)
        raise
    else:
        ex.shutdown()
    finally:
        _stop.clear()


def completed(futures):
    """Como `as_completed`, mas atende um pedido de interrupção enquanto espera."""
    pending = set(futures)
    while pending:
        poll()
        done, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
        yield from done


def when(ts: float) -> str:
    day = "%H:%M" if time.localtime(ts)[:3] == time.localtime()[:3] else "%d/%m %H:%M"
    return time.strftime(day, time.localtime(ts))


def codex_usage(timeout: float = 20) -> tuple[float, float] | None:
    """(fração usada da janela de 5 h do Codex, quando renova), perguntando ao próprio CLI; não chama modelo nenhum."""
    exe = find_cli("codex")
    if not exe:
        return None
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
    try:
        with tempfile.TemporaryDirectory(prefix="litsynth-codex-") as tmp:
            p = subprocess.Popen([exe, "app-server"], cwd=tmp, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True, start_new_session=True)
            lines: queue.Queue = queue.Queue()
            threading.Thread(target=lambda: [lines.put(x) for x in p.stdout], daemon=True).start()
            end = time.monotonic() + timeout

            def ask(message: dict) -> dict:
                p.stdin.write(json.dumps(message) + "\n")
                p.stdin.flush()
                while "id" in message:
                    reply = json.loads(lines.get(timeout=max(0.1, end - time.monotonic())))
                    if reply.get("id") == message["id"]:
                        return reply["result"]
                return {}

            try:
                ask({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "litsynth", "version": "0"}}})
                ask({"method": "initialized"})
                window = ask({"id": 2, "method": "account/rateLimits/read", "params": None})["rateLimits"]["primary"]
            finally:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
        return window["usedPercent"] / 100, float(window["resetsAt"])
    except (OSError, KeyError, TypeError, ValueError, queue.Empty) as e:  # a resposta tem dados da conta: não vai para o log
        obs.event("codex_usage_unavailable", error=type(e).__name__)
        return None


def _note_quota(info: dict) -> None:
    windows = info.get("unifiedWindows") or {}
    five, week = windows.get("five_hour") or {}, windows.get("seven_day") or {}
    with _quota_lock:
        if five.get("utilization") is not None and five.get("resetsAt"):
            _quota.update(used=float(five["utilization"]), resets=float(five["resetsAt"]))
        if info.get("status") == "rejected" and info.get("rateLimitType") == "five_hour" and info.get("resetsAt"):
            _quota.update(used=1.0, resets=float(info["resetsAt"]))
        if week.get("utilization") is not None:
            _quota["week"] = float(week["utilization"])


def _refresh_codex() -> None:
    state = _others["codex"]
    with _quota_lock:
        now = time.time()
        if now < state["forced"] or now - state["checked"] < CHECK_EVERY:
            return
        state["checked"] = now
    if got := codex_usage():
        with _quota_lock:
            state["used"], state["resets"] = got


def _wait_for_quota(on_wait=None, provider: str = "claude") -> None:
    """Antes de cada chamada: se a assinatura passou do limite (ou recusou), espera a renovação."""
    if getattr(_local, "no_pause", False):
        return
    state = _quota if provider == "claude" else _others[provider]
    start = None
    while True:
        if provider == "codex":
            _refresh_codex()
        with _quota_lock:
            used, resets, limit = state["used"], state["resets"], _quota["max"]
            if used < limit or time.time() >= resets + RESET_MARGIN:
                break
            announce = state["announced"] != resets
            state["announced"] = resets
        until = when(resets + RESET_MARGIN)
        if announce:
            obs.event("quota_pause", provider=provider, used=used, limit=limit, resets=resets)
            if provider == "opencode":
                said = (f"  o OpenCode Go recusou por cota e não informa quando volta: nova tentativa às {until} (a cada "
                        f"{PROBE // 60} min, por até {GIVE_UP / 3600:g} h)")
            else:
                said = f"  cota de 5 h do {LABELS[provider]} em {used:.0%} (limite {limit:.0%}): pausado até {until}"
                if provider == "claude":
                    said += f"; uso da semana: {_quota['week']:.0%}"
            print(said + ". Deixe o litsynth aberto, que ele continua sozinho; Ctrl+C interrompe.", flush=True)
        if _stop.is_set():
            raise BackendError("pausa pela cota interrompida")
        poll()
        start = start or time.time()
        if on_wait:
            on_wait(f"pausado pela cota do {LABELS[provider]} até {until}", time.time() - start)
        time.sleep(1)
    if start:
        obs.event("quota_resume", provider=provider, waited=round(time.time() - start))


_REFUSED = {"codex": re.compile(r"(?i)usage limit|rate.?limit"),
            "opencode": re.compile(r"(?i)provider\.quota|insufficient balance|usage limit|rate.?limit|\"status\": ?(?:402|429)\b")}
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def retry_time(message: str) -> float:
    """O horário de volta escrito na recusa do Codex ("try again at Dec 1st, 2026 12:17 AM" ou "in 2 hours"); 0 se não há."""
    if m := re.search(r"try again at (\w{3})\w* (\d{1,2})(?:st|nd|rd|th)?, (\d{4}),? (\d{1,2}):(\d{2}) ?([AP]M)", message):
        month, day, year, hour, minute, half = m.groups()
        if month in _MONTHS:
            hour = int(hour) % 12 + (12 if half == "PM" else 0)
            return time.mktime((int(year), _MONTHS.index(month) + 1, int(day), hour, int(minute), 0, 0, 0, -1))
    if m := re.search(r"try again in((?:\s*(?:\d+\s*(?:days?|hours?|minutes?)|and|,))+)", message):
        units = {"day": 86400, "hour": 3600, "minute": 60}
        return time.time() + sum(int(n) * units[u] for n, u in re.findall(r"(\d+)\s*(day|hour|minute)", m[1]))
    return 0.0


def _refusal(provider: str, message: str) -> BackendError | None:
    """O erro que a recusa por cota do Codex ou do OpenCode vira: esperar e repetir, ou parar a etapa."""
    if not _REFUSED[provider].search(message):
        return None
    state, now = _others[provider], time.time()
    resets = retry_time(message) if provider == "codex" else 0.0
    if provider == "codex" and not resets:
        got = codex_usage()
        resets = got[1] if got and got[0] >= 0.99 and got[1] > now else 0.0
    if resets - now > LONG:
        return QuotaExhausted(f"a cota do {LABELS[provider]} acabou e só volta em {when(resets)}. Rode de novo depois disso, ou "
                              "troque o modelo no litsynth.toml: o que já foi feito está salvo.")
    with _quota_lock:
        if not resets:
            state["since"] = state["since"] or now
            if now - state["since"] >= GIVE_UP:
                return QuotaExhausted(f"o {LABELS[provider]} continua recusando por cota há {GIVE_UP / 3600:g} h. Confira o uso na "
                                      "sua conta e rode de novo, ou troque o modelo no litsynth.toml: o que já foi feito está salvo.")
            resets = now + PROBE - RESET_MARGIN
        state.update(used=1.0, resets=resets, forced=resets + RESET_MARGIN)
    return _LimitReached(f"{LABELS[provider]}: cota recusada")


def parse(spec: str) -> tuple[str, str, str | None]:
    """"codex:gpt-6-luna@high" -> ("codex", "gpt-6-luna", "high"); "gemma4:26b" -> ("local", "gemma4:26b", None)."""
    head, sep, rest = spec.partition(":")
    if sep and head in PROVIDERS:
        model, _, effort = rest.partition("@")
        return head, model, effort or None
    return "local", spec.removeprefix("local:"), None


def find_cli(name: str) -> str | None:
    env = names.getenv(f"{name.upper()}_BIN")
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
    cfg = {"$schema": "https://opencode.ai/config.json", "agents": {"litsynth": {
        "mode": "primary", "system": system, "permissions": [{"action": "*", "resource": "*", "effect": "deny"}]}}}
    (work / "opencode.json").write_text(json.dumps(cfg, ensure_ascii=False))
    (work / "xdg").mkdir(exist_ok=True)  # config global vazia: sem AGENTS.md, memórias ou plugins do usuário
    ref = f"{model}#{effort}" if effort else model
    return [exe, "run", "--standalone", "--model", ref, "--agent", "litsynth", "--format", "json"], {"XDG_CONFIG_HOME": str(work / "xdg")}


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
    if spec == NO_REVIEWER:  # quem chama tem de pular o segundo avaliador; nunca virar um modelo local
        raise BackendError("este projeto está sem revisor ([models] reviewer = \"none\"); esta etapa pediu um")
    waits = iter(RETRY_WAITS)
    while True:
        if (provider := parse(spec)[0]) != "local":
            _wait_for_quota(on_wait, provider)
        try:
            return _run_once(spec, messages, on_token, on_wait)
        except _LimitReached:
            if getattr(_local, "no_pause", False):
                raise
        except BackendError as e:
            pause = next(waits, None) if any(t in str(e) for t in TRANSIENT) else None
            if pause is None:
                raise
            obs.event("llm_backend_retry", model=spec, wait=pause)
            time.sleep(pause)


def _run_once(spec: str, messages: list[dict], on_token=None, on_wait=None) -> str:
    provider, model, effort = parse(spec)
    exe = find_cli(provider)
    if not exe:
        raise BackendError(f"CLI '{provider}' não encontrado (instale, faça login ou defina LITSYNTH_{provider.upper()}_BIN)")
    system, prompt = split_messages(messages)
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV and not k.startswith("CLAUDECODE")}
    env.setdefault("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "64000")  # o Advisor pode reescrever o documento inteiro
    t0 = time.time()
    raw: list[str] = []
    streamed, texts, final, errors = [], [], None, []
    reported: set[str] = set()
    limit: dict = {}  # recusa por cota nesta chamada
    if record.active():
        record.note(effort=effort, cli=cli_version(exe))
    with tempfile.TemporaryDirectory(prefix="litsynth-llm-") as tmp:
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
            state = "waiting for the model"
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
                        if provider == "claude" and d.get("type") == "rate_limit_event":
                            info = d.get("rate_limit_info") or {}
                            _note_quota(info)
                            if info.get("status") == "rejected":
                                limit = info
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
                        state = "thinking"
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
        resets = float(limit.get("resetsAt") or 0)
        if limit.get("rateLimitType") == "seven_day":
            raise QuotaExhausted(f"a cota semanal do Claude acabou; renova em {when(resets) if resets else 'data não informada'}. "
                                 "Rode /auto depois disso, ou troque o modelo no litsynth.toml: o que já foi feito está salvo.") from exc
        if limit.get("rateLimitType") == "five_hour" and resets > time.time():
            raise _LimitReached(str(exc)) from exc
        if provider in _REFUSED:  # só as mensagens de erro do programa; nunca o texto do modelo
            said = " ".join([*map(str, errors), *(x for x in raw if '"type":"error"' in x.replace(" ", "") or "turn.failed" in x),
                             stderr[-2000:]])
            if refused := _refusal(provider, said):
                raise refused from exc
        raise exc
    if provider in _others:
        _others[provider]["since"] = 0.0
    if on_token and not streamed:
        on_token(out)
    usage = {k: _quota[k] for k in ("used", "resets", "week")} if provider == "claude" and _quota["resets"] else {}
    obs.event("llm_backend", provider=provider, model=model, effort=effort, secs=secs, prompt_chars=len(system) + len(prompt),
              resp_chars=len(out), **usage)  # o uso da cota alimenta a estimativa (study/estimate.py)
    return out
