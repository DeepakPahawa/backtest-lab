"""Repeating jobs (live reconciliation) and the live jobs' wiring."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from backtestlab.core.market import IST
from backtestlab.data.calendar import TradingCalendar
from backtestlab.scheduler import JobSpec, RunLog, Scheduler, build_jobs
from backtestlab.settings import LiveSettings, Settings

CAL = TradingCalendar(holidays=[])
MON, SAT = date(2025, 6, 2), date(2025, 6, 7)


def at(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), tzinfo=IST)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _sched(tmp_path: Path, clock: Clock, runs: list[datetime], fail: bool = False) -> Scheduler:
    def run() -> dict[str, Any]:
        runs.append(clock.now)
        if fail:
            raise RuntimeError("boom")
        return {}

    job = JobSpec("rec", time(9, 15), run, "", every=timedelta(minutes=2), until=time(15, 35))
    return Scheduler([job], CAL, RunLog(tmp_path / "runs.jsonl"), clock=clock)


@pytest.mark.parametrize("fail", [False, True])
def test_repeating_job_runs_every_interval_inside_its_window(tmp_path: Path, fail: bool) -> None:
    clock = Clock(at(MON, 9, 0))
    runs: list[datetime] = []
    sched = _sched(tmp_path, clock, runs, fail)
    assert sched.run_pending() == []
    assert sched.next_wake(clock.now) == at(MON, 9, 15)
    clock.now = at(MON, 9, 15)
    sched.run_pending()
    sched.run_pending()  # not again within the interval, even after a failure
    assert runs == [at(MON, 9, 15)]
    assert sched.next_wake(clock.now) == at(MON, 9, 17)
    clock.now = at(MON, 9, 17)
    sched.run_pending()
    assert len(runs) == 2
    clock.now = at(MON, 15, 40)
    assert sched.run_pending() == []
    assert sched.next_wake(clock.now) == at(date(2025, 6, 3), 9, 15)


def test_repeating_job_remembers_last_run_across_restarts(tmp_path: Path) -> None:
    clock = Clock(at(MON, 10, 0))
    runs: list[datetime] = []
    _sched(tmp_path, clock, runs).run_pending()
    clock.now = at(MON, 10, 1)
    _sched(tmp_path, clock, runs).run_pending()  # a fresh scheduler reads the run log
    assert len(runs) == 1


def test_repeating_job_skips_weekends(tmp_path: Path) -> None:
    clock = Clock(at(SAT, 11, 0))
    runs: list[datetime] = []
    sched = _sched(tmp_path, clock, runs)
    assert sched.run_pending() == []
    assert sched.next_wake(clock.now) == at(date(2025, 6, 9), 9, 15)


def test_live_jobs_only_when_enabled() -> None:
    names = {j.name for j in build_jobs(Settings(_env_file=None))}
    assert not any(n.startswith("live_") for n in names)
    live = Settings(_env_file=None, live=LiveSettings(enabled=True, login_reminder_times=["08:45"]))
    jobs = {j.name: j for j in build_jobs(live)}
    assert {"live_login_reminder_0845", "live_cycle", "live_reconcile"} <= set(jobs)
    assert jobs["live_cycle"].at == time(15, 0)
    assert jobs["live_reconcile"].every == timedelta(minutes=2)
