"""Time of each step: elapsed, estimated time left (recalculated at every progress notice) and what earlier runs took.

Code only, no model. The estimate is the observed pace (blended with the pace of earlier runs of the same step while few
items are done) times the items left; it is an order of magnitude, and the text says "about"."""
from __future__ import annotations

import statistics
import time

PRIOR_WEIGHT = 2  # earlier runs count as this many items while the current run has few


def fmt(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        m, s = divmod(s, 60)
        return f"{m} min" + (f" {s:02d} s" if m < 10 else "")
    h, m = divmod(s // 60, 60)
    return f"{h} h {m:02d} min"


def eta(elapsed: float, done: int, total: int, prior_rate: float | None = None) -> float | None:
    """Seconds left, or None when nothing is known yet (no item finished and no earlier run)."""
    left = total - done
    if left <= 0:
        return 0.0
    if done <= 0 and not prior_rate:
        return None
    rate = (elapsed + (prior_rate or 0) * PRIOR_WEIGHT) / (done + (PRIOR_WEIGHT if prior_rate else 0))
    return left * rate


class Clock:
    def __init__(self, prior_rate: float | None = None, now=time.monotonic):
        self._now, self.prior_rate = now, prior_rate
        self.t0 = now()
        self.done = self.total = 0

    def elapsed(self) -> float:
        return self._now() - self.t0

    def tick(self, done: int, total: int) -> str:
        self.done, self.total = done, total
        left = eta(self.elapsed(), done, total, self.prior_rate)
        out = f" · {fmt(self.elapsed())} elapsed"
        return out + (f", about {fmt(left)} left" if left else "")


_active: Clock | None = None


def start(prior_rate: float | None = None) -> Clock:
    global _active
    _active = Clock(prior_rate)
    return _active


def stop() -> Clock | None:
    global _active
    c, _active = _active, None
    return c


def note(done: int, total: int) -> str:
    """Suffix for a progress line ("· 2 min elapsed, about 5 min left"); empty when no step is being timed."""
    return _active.tick(done, total) if _active else ""


def record(con, study: str, step: str, arg: str | None, seconds: float, items: int) -> None:
    con.execute("INSERT INTO step_times(study,step,arg,seconds,items) VALUES(?,?,?,?,?)", (study, step, arg or "", seconds, items))
    con.commit()


def _runs(con, step: str, arg: str | None, limit: int = 5) -> list:
    return con.execute("SELECT seconds, items FROM step_times WHERE step=? AND arg=? ORDER BY id DESC LIMIT ?",
                       (step, arg or "", limit)).fetchall()


def prior_rate(con, step: str, arg: str | None) -> float | None:
    """Median seconds per item of the last runs of this step (any study on this machine)."""
    rates = [r[0] / r[1] for r in _runs(con, step, arg) if r[1] > 0 and r[0] > 0]
    return statistics.median(rates) if rates else None


def usual(con, step: str, arg: str | None) -> tuple[float, int] | None:
    """(median seconds, how many runs) of the last runs of this step, for the line before it starts."""
    runs = _runs(con, step, arg)
    return (statistics.median(r[0] for r in runs), len(runs)) if runs else None


def total(con, study: str) -> float:
    return con.execute("SELECT COALESCE(SUM(seconds),0) FROM step_times WHERE study=?", (study,)).fetchone()[0]
