"""A simulation run's progress writes: throttled, never dropped (``ProgressThrottle``)."""

from ada.comms.rest.formats.simulation import ProgressThrottle


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make():
    clock, writes, later = Clock(), [], []
    throttle = ProgressThrottle(
        write=lambda f, s: writes.append((f, s)), call_later=lambda d, fn: later.append((d, fn)), clock=clock
    )
    return throttle, clock, writes, later


def test_a_stage_that_follows_at_once_is_written():
    """The bug: "applying the settings" then "running the solver" 1 ms apart; the second was dropped."""
    t, clock, writes, _ = make()
    t.report(0.10, "applying the settings")
    clock.t += 0.001
    t.report(0.15, "running the solver")
    assert writes == [(0.10, "applying the settings"), (0.15, "running the solver")]


def test_ticks_of_one_stage_are_held_and_the_latest_flushed():
    t, clock, writes, later = make()
    t.report(0.1, "solving")
    for f in (0.2, 0.3, 0.4):
        clock.t += 0.05
        t.report(f, "solving")
    assert writes == [(0.1, "solving")]
    assert len(later) == 1  # one flush scheduled for the lot
    delay, flush = later[0]
    assert 0 < delay <= 0.25
    clock.t += delay
    flush()
    assert writes[-1] == (0.4, "solving")


def test_a_flush_after_a_newer_write_writes_nothing_twice():
    t, clock, writes, later = make()
    t.report(0.1, "a")
    clock.t += 0.1
    t.report(0.2, "a")  # held
    clock.t += 0.01
    t.report(0.3, "b")  # stage change: written, and the held tick is superseded
    later[0][1]()
    assert writes == [(0.1, "a"), (0.3, "b")]


def test_the_end_is_never_held():
    t, clock, writes, _ = make()
    t.report(0.5, "x")
    clock.t += 0.01
    t.report(1.0, "x")
    assert writes[-1] == (1.0, "x")
