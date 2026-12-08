from litsynth import db
from litsynth.tools import clock


def test_fmt():
    assert clock.fmt(42) == "42 s"
    assert clock.fmt(200) == "3 min 20 s"
    assert clock.fmt(1500) == "25 min"
    assert clock.fmt(3900) == "1 h 05 min"


def test_eta_recalculates_with_observed_pace():
    assert clock.eta(0, 0, 10) is None
    assert clock.eta(100, 10, 50) == 400  # 10 s per item, 40 left
    assert clock.eta(100, 50, 50) == 0
    # an earlier run's pace is used before anything finishes, and fades as items are done
    assert clock.eta(0, 0, 10, prior_rate=5) == 50
    assert clock.eta(200, 20, 30, prior_rate=5) < clock.eta(200, 20, 30, prior_rate=50) < 10 * 50


def test_clock_tick_text():
    c = clock.Clock(now=iter([0, 100, 100]).__next__)
    line = c.tick(10, 50)
    assert "elapsed" in line and "about 6 min 40 s left" in line
    assert "left" not in clock.Clock(now=iter([0, 5, 5]).__next__).tick(5, 5)


def test_note_only_while_a_step_is_timed():
    clock.stop()
    assert clock.note(1, 2) == ""
    clock.start()
    assert "elapsed" in clock.note(1, 2)
    clock.stop()


def test_history_feeds_next_estimate(tmp_path):
    con = db.connect(tmp_path / "x.db")
    assert clock.usual(con, "screen", "title") is None and clock.prior_rate(con, "screen", "title") is None
    clock.record(con, "s", "screen", "title", 100, 50)
    clock.record(con, "s", "screen", "title", 300, 100)
    clock.record(con, "s", "screen", "fulltext", 999, 3)
    assert clock.prior_rate(con, "screen", "title") == 2.5
    assert clock.usual(con, "screen", "title") == (200, 2)
    assert clock.total(con, "s") == 1399
