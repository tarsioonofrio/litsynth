"""Hosted models through the official CLIs (the user's subscriptions): `claude -p`, `codex exec` and `opencode run`.

Model specification in litsynth.toml: "provider:model[@effort]". Without a known prefix = local OpenAI-compatible endpoint.
Claude's 5 h quota is respected: the CLI reports in each call how much of the window was used, and the following calls wait for
the renewal when it passes the limit ([quota] in litsynth.toml).

Here the CLI is only "text goes in, text comes out": no tools, memories, hooks, MCPs or user instructions, in an empty folder,
because the prompt contains UNTRUSTED text (abstracts and PDFs). `temperature` is not supported by these CLIs.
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

import httpx

from . import names, obs, record
from .tools import pace

PROVIDERS = ("claude", "codex", "opencode")
FALLBACK_DIRS = ("~/.local/bin", "~/.opencode/bin")
# credentials the CLIs do not need to see; API keys are removed so that usage falls on the subscription, not on per-token billing
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "PROXY_USER", "PROXY_PASS",
             "PUCRS_USER", "PUCRS_PASS", "ELSEVIER_API_KEY", "SCOPUS", "SEMANTIC_SCHOLAR_API_KEY", "SEMANTIC_SCHOLAR",
             "IEEE_API_KEY", "IEEE")
TIMEOUT = 1800
# each `opencode run --standalone` opens the same SQLite database; simultaneous starts gave "database is locked"
STAGGER = {"opencode": 3.0}  # minimum interval (s) between starts; once started, the calls go on in parallel
_starting = threading.Lock()
_started: dict[str, float] = {}


class BackendError(RuntimeError):
    pass


class QuotaExhausted(BackendError):
    """The weekly quota is over: no use waiting nor trying the next calls."""


class TextNotAllowed(QuotaExhausted):
    """A provider with fulltext = false was asked to read more than metadata. Stops the stage, like an exhausted quota:
    repeating it for each article would only fail again."""


class _LimitReached(BackendError):
    """The 5 h window ran out during the call: it is possible to wait and repeat."""


# ---------------------------------------------------------------- subscription quota

NO_REVIEWER = "none"  # [models] reviewer: without a second assessor (the person's choice, declared in the reports)


def checker(models: dict) -> str:
    """Who checks quotes and paragraphs: the Reviewer or, without it, the Advisor. Accepts {"B", "C"} or the role names."""
    reviewer = models.get("B", models.get("reviewer"))
    return reviewer if reviewer != NO_REVIEWER else models.get("C", models.get("advisor"))


QUOTA_DEFAULT = 80  # % of the 5 h window from which calls wait; the remainder is left for the rest of your usage
RESET_MARGIN = 60  # seconds after the reported renewal time
_quota = {"max": QUOTA_DEFAULT / 100, "used": 0.0, "resets": 0.0, "week": 0.0, "announced": 0.0}
_quota_lock = threading.Lock()
# Codex: usage is asked to the CLI itself. OpenCode Go: only known by the refusal, which does not say when the quota comes back
_others = {"codex": {"used": 0.0, "resets": 0.0, "announced": 0.0, "checked": 0.0, "forced": 0.0, "since": 0.0},
           "opencode": {"used": 0.0, "resets": 0.0, "announced": 0.0, "checked": 0.0, "forced": 0.0, "since": 0.0}}
LABELS = {"claude": "Claude", "codex": "Codex", "opencode": "OpenCode Go"}
CHECK_EVERY = 60  # seconds between usage questions to Codex
PROBE = 900  # without a return time: new attempt after this
LONG = 5 * 3600 + 900  # a return further than this is not the 5 h window (week or month): stops instead of waiting
GIVE_UP = 5.5 * 3600  # without a return time, gives up after this
_stop = threading.Event()  # interruption: wakes whoever is waiting for the quota inside a group of parallel calls
_local = threading.local()
cancel_check = None  # the screen puts here the function that raises KeyboardInterrupt when the person asks to stop


def set_quota(percent) -> None:
    """Limit of the 5 h window; 100 = only stop when it runs out."""
    if not isinstance(percent, (int, float)) or not 0 < percent <= 100:
        raise SystemExit("litsynth: [quota] five_hour in litsynth.toml must be a number between 1 and 100")
    _quota["max"] = percent / 100


@contextlib.contextmanager
def no_pause():
    """Calls in which the person is waiting for the answer (chat, doctor): they do not hold for the limit; if it is over, they say so."""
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
    """Group of parallel calls that stays interruptible even with calls stopped waiting for the quota."""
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
    """Like `as_completed`, but serves an interruption request while waiting."""
    pending = set(futures)
    while pending:
        poll()
        done, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
        yield from done


def when(ts: float) -> str:
    day = "%H:%M" if time.localtime(ts)[:3] == time.localtime()[:3] else "%d/%m %H:%M"
    return time.strftime(day, time.localtime(ts))


def codex_usage(timeout: float = 20) -> tuple[float, float] | None:
    """(used fraction of Codex's 5 h window, when it renews), asking the CLI itself; calls no model."""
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
    except (OSError, KeyError, TypeError, ValueError, queue.Empty) as e:  # the response has account data: it does not go to the log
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
    """Before each call: if the subscription passed the limit (or refused), waits for the renewal."""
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
                said = (f"  OpenCode Go refused for quota and does not say when it comes back: new attempt at {until} (every "
                        f"{PROBE // 60} min, for up to {GIVE_UP / 3600:g} h)")
            else:
                said = f"  5 h quota of {LABELS[provider]} at {used:.0%} (limit {limit:.0%}): paused until {until}"
                if provider == "claude":
                    said += f"; week usage: {_quota['week']:.0%}"
            print(said + ". Leave litsynth open, it continues by itself; Ctrl+C interrupts.", flush=True)
        if _stop.is_set():
            raise BackendError("quota pause interrupted")
        poll()
        start = start or time.time()
        if on_wait:
            on_wait(f"paused by the quota of {LABELS[provider]} until {until}", time.time() - start)
        time.sleep(1)
    if start:
        obs.event("quota_resume", provider=provider, waited=round(time.time() - start))


_REFUSED = {"codex": re.compile(r"(?i)usage limit|rate.?limit"),
            "opencode": re.compile(r"(?i)provider\.quota|insufficient balance|usage limit|rate.?limit|\"status\": ?(?:402|429)\b")}
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def retry_time(message: str) -> float:
    """The return time written in Codex's refusal ("try again at Dec 1st, 2026 12:17 AM" or "in 2 hours"); 0 if there is none."""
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
    """The error a Codex or OpenCode quota refusal turns into: wait and repeat, or stop the stage."""
    if not _REFUSED[provider].search(message):
        return None
    state, now = _others[provider], time.time()
    resets = retry_time(message) if provider == "codex" else 0.0
    if provider == "codex" and not resets:
        got = codex_usage()
        resets = got[1] if got and got[0] >= 0.99 and got[1] > now else 0.0
    if resets - now > LONG:
        return QuotaExhausted(f"the quota of {LABELS[provider]} ran out and only comes back on {when(resets)}. Run again after that, or "
                              "change the model in litsynth.toml: what was already done is saved.")
    with _quota_lock:
        if not resets:
            state["since"] = state["since"] or now
            if now - state["since"] >= GIVE_UP:
                return QuotaExhausted(f"{LABELS[provider]} has been refusing for quota for {GIVE_UP / 3600:g} h. Check the usage in "
                                      "your account and run again, or change the model in litsynth.toml: what was already done is saved.")
            resets = now + PROBE - RESET_MARGIN
        state.update(used=1.0, resets=resets, forced=resets + RESET_MARGIN)
    return _LimitReached(f"{LABELS[provider]}: quota refused")


def parse(spec: str) -> tuple[str, str, str | None]:
    """"codex:gpt-6-luna@high" -> ("codex", "gpt-6-luna", "high"); "gemma4:26b" -> ("local", "gemma4:26b", None)."""
    head, sep, rest = spec.partition(":")
    if sep and (head in PROVIDERS or head in _api):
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
    """Turns off all active Codex features (includes code_mode_host: without it the execution tools fail closed)."""
    r = subprocess.run([exe, "features", "list"], capture_output=True, text=True, timeout=60)
    on = [p[0] for line in r.stdout.splitlines() if (p := line.split()) and p[-1] == "true"]
    if r.returncode or "code_mode_host" not in on:
        raise BackendError("could not guarantee Codex without tools (did `codex features list` change?); use another provider")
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
    """Exact name of the model, when the CLI event reports it."""
    event = d.get("event") if isinstance(d.get("event"), dict) else {}
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    name = d.get("model") or message.get("model")
    return name if isinstance(name, str) else None


def split_messages(messages: list[dict]) -> tuple[str, str]:
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [m for m in messages if m["role"] != "system"]
    if len(turns) == 1:
        return system, turns[0]["content"]
    convo = "\n\n".join(f"### {'USER' if m['role'] == 'user' else 'ASSISTANT (you)'}\n{m['content']}" for m in turns)
    return system, f"Conversation so far. Answer only the user's last message.\n\n{convo}"


def command(provider: str, exe: str, model: str, effort: str | None, system: str, prompt: str, work: Path) -> tuple[list[str], dict]:
    """(argv, extra variables). The prompt always goes through standard input."""
    system = system or "Answer only with the requested text."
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
    (work / "xdg").mkdir(exist_ok=True)  # empty global config: no AGENTS.md, memories or user plugins
    ref = f"{model}#{effort}" if effort else model
    return [exe, "run", "--standalone", "--model", ref, "--agent", "litsynth", "--format", "json"], {"XDG_CONFIG_HOME": str(work / "xdg")}


def parse_line(provider: str, d: dict) -> tuple[str, str]:
    """CLI JSON event -> (type, text); type: delta | text | final | think | error | ''."""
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
            return "final", item.get("text", "")  # the agent's last message is the answer
        if t in ("turn.failed", "error"):
            return "error", json.dumps(d.get("error") or d.get("message") or d, ensure_ascii=False)
    else:
        if t == "text":
            return "text", d.get("part", {}).get("text", "")
        if t == "error":
            return "error", json.dumps(d.get("error") or d, ensure_ascii=False)
    return "", ""


# transient failures seen in opencode: the local server does not start with several calls at once, or the provider cuts the
# stream in the middle. The answer is discarded whole, so repeating is safe.
TRANSIENT = ("exited before reporting readiness", "stream ended without finish_reason")
RETRY_WAITS = (3, 10)


def _stagger(provider: str) -> None:
    """Waits for its turn to start (applies among the threads of this process)."""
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
    if spec == NO_REVIEWER:  # the caller has to skip the second assessor; never become a local model
        raise BackendError("this project has no reviewer ([models] reviewer = \"none\"); this stage asked for one")
    if parse(spec)[0] in _api:
        out = _run_api(spec, messages, on_wait)
        if on_token:
            on_token(out)
        return out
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
        raise BackendError(f"CLI '{provider}' not found (install it, log in or set LITSYNTH_{provider.upper()}_BIN)")
    system, prompt = split_messages(messages)
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV and k not in api_keys() and not k.startswith("CLAUDECODE")}
    env.setdefault("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "64000")  # the Advisor may read the whole document
    t0 = time.time()
    raw: list[str] = []
    streamed, texts, final, errors = [], [], None, []
    reported: set[str] = set()
    limit: dict = {}  # quota refusal in this call
    if record.active():
        record.note(effort=effort, cli=cli_version(exe))
    with tempfile.TemporaryDirectory(prefix="litsynth-llm-") as tmp:
        work = Path(tmp)
        args, extra = command(provider, exe, model, effort, system, prompt, work)
        (work / "prompt.txt").write_text(prompt)
        with open(work / "prompt.txt") as stdin, open(work / "stderr.txt", "w+") as err:
            # own process group: Ctrl+C arrives only here, and the finally terminates the CLI and its children
            _stagger(provider)
            t0 = time.time()  # waiting in the start queue does not count in the time limit
            p = subprocess.Popen(args, cwd=work, env=env | extra | {"PWD": str(work)}, stdin=stdin, stdout=subprocess.PIPE, stderr=err, text=True,
                                 start_new_session=True)
            lines: queue.Queue = queue.Queue()
            threading.Thread(target=lambda: ([lines.put(x) for x in p.stdout], lines.put(None)), daemon=True).start()
            state = "waiting for the model"
            try:
                while True:
                    if time.time() - t0 > TIMEOUT:
                        errors.append(f"time limit of {TIMEOUT}s")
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
    out = re.sub(r"<budget:token_budget>.*?</budget:token_budget>", "", out, flags=re.S).strip()  # residue seen in opencode
    secs = round(time.time() - t0, 2)
    if reported:
        record.note(model_reported=sorted(reported))
    # Codex emits non-fatal error items; they only fail the call if there is no answer or the process exits with an error
    failed = not out or p.returncode != 0 or (provider != "codex" and errors)
    if failed:
        exc = BackendError(f"{provider}:{model} failed (code {p.returncode}): " + ((" | ".join(errors) or stderr.strip()[-600:]) or "empty answer")[:800])
        art = obs.capture(f"backend-{provider}", {"stdout.jsonl": "".join(raw)[-200_000:], "stderr.txt": stderr[-50_000:],
                                                  "system.txt": system, "prompt.txt": prompt[-100_000:]})
        obs.error("llm.backend", exc, provider=provider, model=model, effort=effort, secs=secs, artifact=str(art))
        resets = float(limit.get("resetsAt") or 0)
        if limit.get("rateLimitType") == "seven_day":
            raise QuotaExhausted(f"Claude's weekly quota is over; it renews on {when(resets) if resets else 'date not reported'}. "
                                 "Run /auto after that, or change the model in litsynth.toml: what was already done is saved.") from exc
        if limit.get("rateLimitType") == "five_hour" and resets > time.time():
            raise _LimitReached(str(exc)) from exc
        if provider in _REFUSED:  # only the program's error messages; never the model's text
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
              resp_chars=len(out), **usage)  # quota usage feeds the estimate (study/estimate.py)
    return out


# ---------------------------------------------------------------- OpenAI-compatible APIs (free tiers and others)
# Text in, text out over HTTP: no tools. One pinned model per role: a router that picks the model would let different models
# judge the articles of the same study.

API_TRIES = 3
API_SHORT_WAIT = 120  # a refusal asking to wait longer than this stops the stage instead of holding it
_api: dict[str, dict] = {}
_ROUTERS = re.compile(r"(?i)(^|/)(auto|free|router)(:free)?$")


def set_providers(providers: dict | None) -> None:
    """[providers.NAME] of litsynth.toml: base_url, key_env, rpm, rpd, fulltext."""
    found = {}
    for name, cfg in (providers or {}).items():
        url = str(cfg.get("base_url", "")).rstrip("/")
        if name in (*PROVIDERS, "local", NO_REVIEWER) or not re.fullmatch(r"[A-Za-z][\w-]*", name):
            raise SystemExit(f"litsynth: [providers.{name}] in litsynth.toml: choose another name")
        if not re.match(r"https://|http://(localhost|127\.0\.0\.1)[:/]", url):
            raise SystemExit(f"litsynth: [providers.{name}] base_url must start with https:// (http only for localhost)")
        found[name] = {"base_url": url, "key_env": str(cfg.get("key_env", "")), "rpm": float(cfg.get("rpm", 0) or 0),
                       "rpd": int(cfg.get("rpd", 0) or 0), "fulltext": cfg.get("fulltext", False) is True}
    _api.clear()
    _api.update(found)


def api_providers() -> dict[str, dict]:
    return dict(_api)


def api_keys() -> set[str]:
    return {c["key_env"] for c in _api.values() if c["key_env"]}


@contextlib.contextmanager
def metadata_only():
    """Marks a call that sends only titles, abstracts and the protocol: the only kind a provider with fulltext = false gets.
    Everything not marked is refused, so a new step is closed to it until someone says what it sends."""
    previous = getattr(_local, "metadata_only", False)
    _local.metadata_only = True
    try:
        yield
    finally:
        _local.metadata_only = previous


def _today_count(name: str, add: int = 0) -> int:
    path = pace.folder() / f"api-{name}.day"
    with pace.locked(f"api-{name}-day"):
        try:
            day, n = path.read_text().split()
        except (OSError, ValueError):
            day, n = "", "0"
        today = time.strftime("%Y-%m-%d", time.gmtime())
        n = (int(n) if day == today else 0) + add
        if add:
            path.write_text(f"{today} {n}")
    return n


def _run_api(spec: str, messages: list[dict], on_wait=None) -> str:
    name, model, effort = parse(spec)
    cfg = _api[name]
    if _ROUTERS.search(model):
        raise TextNotAllowed(f"{spec}: choose one exact model; a router would let different models judge the same study")
    if not cfg["fulltext"] and not getattr(_local, "metadata_only", False):
        raise TextNotAllowed(f"{name} has fulltext = false, and this step may send the text of the articles or of the report. Allow "
                             f"it with fulltext = true in [providers.{name}] of litsynth.toml, or use another model for this role.")
    key = os.environ.get(cfg["key_env"], "") if cfg["key_env"] else ""
    if cfg["key_env"] and not key:
        raise TextNotAllowed(f"{name}: the key {cfg['key_env']} is not set (litsynth setup, or the .env of the project)")
    obs.register_secrets({cfg["key_env"] or name: key})
    body = {"model": model, "messages": messages, "temperature": 0} | ({"reasoning_effort": effort} if effort else {})
    for attempt in range(1, API_TRIES + 1):
        poll()
        if why := pace.paused(f"api-{name}"):
            raise QuotaExhausted(f"{why}. Run /auto again after that: what was already done is saved.")
        if cfg["rpd"] and _today_count(name) >= cfg["rpd"]:
            raise QuotaExhausted(f"{name}: the {cfg['rpd']} requests of today were used. Run /auto again tomorrow (UTC): what was "
                                 "already done is saved.")
        if cfg["rpm"]:
            pace.wait(f"api-{name}", 60 / cfg["rpm"])
        _today_count(name, 1)
        t = time.time()
        try:
            r = httpx.post(f"{cfg['base_url']}/chat/completions", json=body, timeout=TIMEOUT,
                           headers={"Authorization": f"Bearer {key}"} if key else {})
        except httpx.HTTPError as e:
            obs.error("llm.api", e, provider=name, model=model, secs=round(time.time() - t, 2))
            raise BackendError(f"{name}:{model}: {type(e).__name__}: {str(e)[:200]}") from e
        if r.status_code == 429:
            after = r.headers.get("retry-after", "")
            wait_s = float(after) if after.replace(".", "", 1).isdigit() else 30.0 * attempt
            obs.event("llm_api_refused", provider=name, model=model, status=429, wait=wait_s, body=r.text[:800])
            if attempt == API_TRIES or wait_s > API_SHORT_WAIT or getattr(_local, "no_pause", False):
                pace.pause(f"api-{name}", max(wait_s, 900), "the provider refused for rate limit")
                raise QuotaExhausted(f"{name} refused for rate limit. Run /auto again later: what was already done is saved.")
            end = time.time() + wait_s
            while time.time() < end:
                if _stop.is_set():
                    raise BackendError("quota pause interrupted")
                poll()
                if on_wait:
                    on_wait(f"waiting for the limit of {name}", time.time() - t)
                time.sleep(min(1.0, max(0.0, end - time.time())))
            continue
        try:
            r.raise_for_status()
            data = r.json()
            out = data["choices"][0]["message"]["content"] or ""
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
            art = obs.capture(f"api-{name}", {"response.txt": r.text[:100_000]})
            obs.error("llm.api", e, provider=name, model=model, status=r.status_code, artifact=str(art))
            kind = TextNotAllowed if r.status_code in (401, 402, 403, 404) else BackendError  # key, credit or model: stop
            raise kind(f"{name}:{model}: HTTP {r.status_code}, unusable answer [artifacts: {art}]") from e
        if data.get("model"):
            record.note(model_reported=[data["model"]])
        out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
        if not out:
            raise BackendError(f"{name}:{model}: empty answer")
        obs.event("llm_backend", provider=name, model=model, effort=effort, secs=round(time.time() - t, 2),
                  prompt_chars=sum(len(m["content"]) for m in messages), resp_chars=len(out))
        return out
    raise BackendError(f"{name}:{model}: no answer")
