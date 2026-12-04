"""Observability: structured events, failure artifacts and secret redaction.

Goal: every failure leaves enough evidence to be fixed WITHOUT running the command again and WITHOUT access to the project.
- `event()` writes a JSON line to <project>/logs/events.jsonl (or ~/.local/state/litsynth/ outside a project).
- `error()` records the exception with the full traceback and the context.
- `capture()` saves artifacts (text, JSON, images) of the moment of failure to <project>/debug/artifacts/.
- Everything written goes through `redact()`: values of sensitive variables and credential patterns become <REDACTED:...>.
"""
import contextlib
import json
import os
import re
import sys
import time
import traceback
import uuid
from pathlib import Path

RUN_ID = uuid.uuid4().hex[:8]
_S: dict = {"root": None, "command": "", "verbose": False, "secrets": {}}
SENSITIVE_NAME = re.compile(r"KEY|TOKEN|PASS|SECRET|EMAIL|COOKIE|AUTH|SCOPUS|^IEEE$|PROXY_USER|PUCRS_USER", re.I)
NOT_SECRET = {"SSH_AUTH_SOCK", "GPG_TTY", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY", "SUDO_USER", "USER", "LOGNAME", "USERNAME"}
MAX_FIELD = 6000
_PATTERNS = [
    (re.compile(r"(?i)(x-api-key|authorization|proxy-authorization|x-els-apikey)(\"?\s*[:=]\s*\"?)((?:(?:Basic|Bearer|Digest|Token) )?[^\s\"',;]+)"), r"\1\2<REDACTED>"),
    (re.compile(r"://([^/@\s:\"'<>]+):([^/@\s\"'<>]+)@"), "://<REDACTED>:<REDACTED>@"),
    (re.compile(r"(?i)([?&](?:api[_-]?key|apikey|access[_-]token|token)=)[^&\s\"'<>\\]+"), r"\1<REDACTED>"),
]


def init(root: Path | None, command: str = "", verbose: bool = False) -> None:
    _S.update(root=Path(root) if root else None, command=command, verbose=verbose)


def root() -> Path | None:
    return _S["root"]


def command() -> str:
    return _S["command"]


def register_secrets(values: dict[str, str]) -> None:
    """Values (from loaded .env files) to mask, regardless of the variable's name."""
    for k, v in values.items():
        if v and len(v) >= 6:
            _S["secrets"][v] = k


def _secret_values() -> dict[str, str]:
    out = dict(_S["secrets"])
    for k, v in os.environ.items():
        if SENSITIVE_NAME.search(k) and k not in NOT_SECRET and v and len(v) >= 4 and not k.startswith(("LITSYNTH_", "LIT_REVIEW_")):
            out.setdefault(v, k)
    return out


def redact(obj):
    if isinstance(obj, str):
        s = obj
        for v, name in sorted(_secret_values().items(), key=lambda kv: -len(kv[0])):
            s = s.replace(v, f"<REDACTED:{name}>")
        for rx, rep in _PATTERNS:
            s = rx.sub(rep, s)
        return s
    if isinstance(obj, dict):
        return {redact(k) if isinstance(k, str) else k: redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj


CREDENTIAL_NAME = re.compile(r"KEY|TOKEN|PASS|SECRET", re.I)


def redact_data(obj):
    """For research data (database responses): masks only credentials, so as not to change the text that will be reprocessed.

    `redact` masks any value of a sensitive variable, even short or common ones (a user name, "true"), which in a log is
    harmless and here would corrupt the response.
    """
    if isinstance(obj, str):
        s = obj
        for v, name in sorted(_secret_values().items(), key=lambda kv: -len(kv[0])):
            if len(v) >= 8 and CREDENTIAL_NAME.search(name):
                s = s.replace(v, f"<REDACTED:{name}>")
        for rx, rep in _PATTERNS:
            s = rx.sub(rep, s)
        return s
    if isinstance(obj, dict):
        return {k: redact_data(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_data(v) for v in obj]
    return obj


def _trim(v):
    if isinstance(v, str) and len(v) > MAX_FIELD:
        return v[:4000] + f"\n...[{len(v) - 5000} caracteres omitidos]...\n" + v[-1000:]
    if isinstance(v, dict):
        return {k: _trim(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_trim(x) for x in v][:200]
    return v


def log_dir() -> Path:
    d = (_S["root"] / "logs") if _S["root"] else (Path.home() / ".local/state/litsynth")
    d.mkdir(parents=True, exist_ok=True)
    return d


def debug_dir() -> Path:
    d = (_S["root"] / "debug") if _S["root"] else (Path.home() / ".local/state/litsynth/debug")
    d.mkdir(parents=True, exist_ok=True)
    return d


def event(kind: str, **fields) -> None:
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "run": RUN_ID, "cmd": _S["command"], "kind": kind, **fields}
    rec = redact(_trim(rec))
    try:
        f = log_dir() / "events.jsonl"
        if f.exists() and f.stat().st_size > 20_000_000:
            f.replace(f.with_name("events.1.jsonl"))
        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass  # observability never brings down the program
    if _S["verbose"]:
        short = {k: v for k, v in rec.items() if k not in ("ts", "run", "cmd", "traceback")}
        print(f"[{kind}] {json.dumps(short, ensure_ascii=False, default=str)[:300]}", file=sys.stderr)


def error(where: str, exc: BaseException, **ctx) -> None:
    event("error", where=where, type=type(exc).__name__, message=str(exc),
          traceback="".join(traceback.format_exception(type(exc), exc, exc.__traceback__)), **ctx)


def capture(name: str, files: dict) -> str:
    """Saves artifacts of the moment of failure. Values: str/dict/list (text/JSON) or bytes (image etc.)."""
    d = debug_dir() / "artifacts" / f"{time.strftime('%Y%m%d-%H%M%S')}-{RUN_ID}-{re.sub(r'[^A-Za-z0-9._-]+', '_', name)[:60]}"
    d.mkdir(parents=True, exist_ok=True)
    names = []
    for fname, content in files.items():
        try:
            if isinstance(content, bytes):
                (d / fname).write_bytes(content)
            else:
                text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=2, default=str)
                (d / fname).write_text(redact(text), encoding="utf-8")
            names.append(fname)
        except OSError:
            pass
    event("artifact", path=str(d), files=names)
    return str(d)


@contextlib.contextmanager
def timed(kind: str, **ctx):
    t = time.time()
    extra: dict = {}
    try:
        yield extra
    except BaseException as e:
        error(kind, e, secs=round(time.time() - t, 2), **ctx, **extra)
        raise
    else:
        event(kind, secs=round(time.time() - t, 2), ok=True, **ctx, **extra)


def read_events(n: int = 200) -> list[dict]:
    f = log_dir() / "events.jsonl"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines()[-n * 3:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out[-n:]
