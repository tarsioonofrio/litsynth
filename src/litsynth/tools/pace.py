"""Pace of the requests to each service, so that none of them blocks this machine (user request, 04/12/2026).

Both the interval between requests and the pause after a refusal are kept in files, so they hold across processes and runs.
"""
import fcntl
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from .. import obs, record

PAUSED = "paused after a refusal"


def _folder() -> Path:
    path = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "litsynth" / "pace"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _file(key: str, kind: str) -> Path:
    return _folder() / f"{re.sub(r'[^A-Za-z0-9._-]', '_', key)}.{kind}"


@contextmanager
def _locked(key: str):
    with _file(key, "last").open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield fh


def _write(fh, value: float) -> None:
    fh.seek(0)
    fh.truncate()
    fh.write(str(value))
    fh.flush()


def wait(key: str, interval: float) -> None:
    """Waits until `interval` seconds have passed since the last request marked under `key`, by any process."""
    if record.replay_now():
        return
    with _locked(key) as fh:
        fh.seek(0)
        try:
            last = float(fh.read() or 0)
        except ValueError:
            last = 0.0
        if 0 < (left := interval - (time.time() - last)) <= interval:
            time.sleep(left)
        _write(fh, time.time())


def mark(key: str) -> None:
    """The next interval counts from now (the end of a long operation)."""
    if record.replay_now():
        return
    with _locked(key) as fh:
        _write(fh, time.time())


def pause(key: str, seconds: float, why: str) -> None:
    """Nothing else is sent under `key` until the pause ends."""
    if record.replay_now():
        return
    until = time.time() + seconds
    _file(key, "pause").write_text(f"{until}\n{why}\n")
    obs.event("service_paused", service=key, seconds=round(seconds), why=why)


def paused(key: str) -> str:
    """Empty if `key` may be used; otherwise the message that says until when and why."""
    if record.replay_now():
        return ""
    try:
        until, why = _file(key, "pause").read_text().split("\n")[:2]
        until = float(until)
    except (OSError, ValueError):
        return ""
    if time.time() >= until:
        return ""
    return f"{PAUSED} [{key}]: {why}; nothing is sent there until {time.strftime('%d/%m %H:%M', time.localtime(until))}"
