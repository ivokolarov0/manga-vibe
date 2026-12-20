"""ctx.every (Plugin API 82, #489): a job again and again, until the plugin stops."""

import time

import pytest

from app.db import SessionLocal, get_setting, set_setting
from app.plugins import Context, Plugin, manager

KEY = "every-test:runs"


class Ticker(Plugin):
    id = "every-test"


def runs() -> list:
    with SessionLocal() as db:
        return get_setting(db, KEY, []) or []


attempts: list[int] = []


def tick(ctx: Context, label: str) -> None:
    attempts.append(1)
    done = list(get_setting(ctx.db, KEY, []) or [])
    set_setting(ctx.db, KEY, [*done, f"{label}{len(attempts)}"])  # committed by every() after the run
    if len(attempts) == 2:
        raise RuntimeError("the second run fails: rolled back, and the next one still comes")


def test_a_job_runs_again_until_the_plugin_stops(client):
    ticker = Ticker()
    attempts.clear()
    try:
        with SessionLocal() as db:
            thread = Context(ticker, db).every(0.2, tick, "x", first=0.1)
        for _ in range(100):
            if len(runs()) >= 3:
                break
            time.sleep(0.05)
        assert runs()[:2] == ["x1", "x3"]  # the failed second run left nothing, the third still came
        manager.stop_threads(ticker)  # switched off, reloaded
        thread.join(timeout=5)
        assert not thread.is_alive()
        n = len(runs())
        time.sleep(0.5)
        assert len(runs()) == n
    finally:
        manager.stop_threads(ticker)
        with SessionLocal() as db:
            set_setting(db, KEY, None)
            db.commit()


@pytest.mark.parametrize("seconds,first", [(0, 0), (-1, 0), (float("nan"), 0), (float("inf"), 0), (1, float("nan"))])
def test_no_time_is_refused(client, seconds, first):
    with SessionLocal() as db, pytest.raises(ValueError):
        Context(Ticker(), db).every(seconds, tick, "x", first=first)
