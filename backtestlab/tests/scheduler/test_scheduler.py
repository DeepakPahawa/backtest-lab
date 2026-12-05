"""Schedule logic over a fake clock: due times, trading days, catch-up and retries."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core.market import IST
from backtestlab.data.calendar import TradingCalendar
from backtestlab.scheduler import JobSpec, RunLog, Scheduler, build_jobs, due_slot
from backtestlab.scheduler.jobs import NotReadyError
from backtestlab.scheduler.runlog import Attempt
from backtestlab.scheduler.scheduler import next_run
from backtestlab.settings import ScheduleSettings, Settings

CAL = TradingCalendar(holidays=[date(2025, 1, 1)])
MON, TUE, SAT = date(2025, 6, 2), date(2025, 6, 3), date(2025, 6, 7)


def at(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), tzinfo=IST)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def make(tmp_path: Path, run: Callable[[], dict[str, Any]], clock: Clock, **kw: Any) -> Scheduler:
    job = JobSpec("job", time(16, 0), run, "test job")
    return Scheduler([job], CAL, RunLog(tmp_path / "runs.jsonl"), clock=clock, **kw)


def test_due_slot_only_on_trading_days_after_the_time() -> None:
    job = JobSpec("j", time(16, 0), dict, "")
    assert due_slot(job, at(MON, 15, 59), CAL) is None
    assert due_slot(job, at(MON, 16, 0), CAL) == MON
    assert due_slot(job, at(MON, 23, 0), CAL) == MON
    assert due_slot(job, at(SAT, 17), CAL) is None
    assert due_slot(job, at(date(2025, 1, 1), 17), CAL) is None  # holiday


def test_next_run_skips_weekends_and_holidays() -> None:
    job = JobSpec("j", time(16, 0), dict, "")
    assert next_run(job, at(MON, 10), CAL) == at(MON, 16)
    assert next_run(job, at(MON, 16, 0), CAL) == at(TUE, 16)
    assert next_run(job, at(date(2025, 6, 6), 17), CAL) == at(date(2025, 6, 9), 16)
    all_closed = TradingCalendar(holidays=[date(2025, 6, 2) + timedelta(days=i) for i in range(30)])
    with pytest.raises(ValueError, match="no trading day"):
        next_run(job, at(MON, 10), all_closed)


def test_runs_once_per_day_and_records_it(tmp_path: Path) -> None:
    calls: list[int] = []
    clock = Clock(at(MON, 16, 1))

    def run() -> dict[str, Any]:
        calls.append(1)
        return {"rows": 5}

    sched = make(tmp_path, run, clock)
    [first] = sched.run_pending()
    assert first.status == "OK"
    assert first.detail == {"rows": 5}
    assert sched.run_pending() == []  # already done today
    clock.now = at(MON, 22)
    assert sched.run_pending() == []
    clock.now = at(TUE, 16, 1)
    assert len(sched.run_pending()) == 1
    assert len(calls) == 2
    assert [a.slot for a in sched.runlog.recent()] == [MON, TUE]


def test_nothing_runs_before_the_time_or_on_a_holiday(tmp_path: Path) -> None:
    clock = Clock(at(MON, 9))
    sched = make(tmp_path, lambda: {}, clock)
    assert sched.run_pending() == []
    clock.now = at(SAT, 17)
    assert sched.run_pending() == []


def test_a_restart_after_the_due_time_catches_up(tmp_path: Path) -> None:
    sched = make(tmp_path, lambda: {}, Clock(at(MON, 19, 30)))
    assert [a.status for a in sched.run_pending()] == ["OK"]


def test_no_kite_session_is_retried_until_it_works(tmp_path: Path) -> None:
    state = {"logged_in": False}

    def run() -> dict[str, Any]:
        if not state["logged_in"]:
            raise NotReadyError("Not logged in to Kite")
        return {"ok": True}

    clock = Clock(at(MON, 16, 0))
    sched = make(tmp_path, run, clock, retry_minutes=15)
    [a] = sched.run_pending()
    assert (a.status, a.message) == ("SKIPPED", "Not logged in to Kite")
    clock.now = at(MON, 16, 10)
    assert sched.run_pending() == []  # too soon to retry
    clock.now = at(MON, 16, 16)
    assert [a.status for a in sched.run_pending()] == ["SKIPPED"]
    state["logged_in"] = True
    clock.now = at(MON, 16, 40)
    assert [a.status for a in sched.run_pending()] == ["OK"]
    clock.now = at(MON, 17, 30)
    assert sched.run_pending() == []


def test_failures_retry_then_give_up_until_tomorrow(tmp_path: Path) -> None:
    def boom() -> dict[str, Any]:
        raise RuntimeError("kite down")

    clock = Clock(at(MON, 16, 0))
    sched = make(tmp_path, boom, clock, retries=2, retry_minutes=10)
    statuses = []
    for minute in range(0, 200, 11):
        clock.now = at(MON, 16, 0) + timedelta(minutes=minute)
        statuses += [a.status for a in sched.run_pending()]
    assert statuses == ["FAILED"] * 3  # first try + 2 retries
    assert sched.runlog.recent(1)[0].message == "RuntimeError: kite down"
    clock.now = at(TUE, 16, 0)
    assert [a.status for a in sched.run_pending()] == ["FAILED"]  # a new day, a new slot


def test_next_wake(tmp_path: Path) -> None:
    clock = Clock(at(MON, 10))
    sched = make(tmp_path, lambda: {}, clock)
    assert sched.next_wake(clock.now) == at(MON, 16)
    clock.now = at(MON, 16, 1)
    assert sched.next_wake(clock.now) == clock.now  # due, not yet run
    sched.run_pending()
    assert sched.next_wake(clock.now) == at(TUE, 16)

    sched2 = make(tmp_path / "b", lambda: (_ for _ in ()).throw(NotReadyError("no")), clock)
    sched2.run_pending()
    assert sched2.next_wake(clock.now) == at(MON, 16, 16)

    sched3 = make(tmp_path / "c", lambda: 1 / 0, clock, retries=0)  # type: ignore[arg-type, return-value]
    sched3.run_pending()
    assert sched3.next_wake(clock.now) == at(TUE, 16)


def test_serve_loops_until_stopped(tmp_path: Path) -> None:
    clock = Clock(at(MON, 16, 1))
    calls: list[int] = []

    def run() -> dict[str, Any]:
        calls.append(1)
        return {}

    sched = make(tmp_path, run, clock)
    sleeps: list[float] = []
    stops = iter([False, False, True])

    def sleep(sec: float) -> None:
        sleeps.append(sec)
        clock.now += timedelta(seconds=sec)

    sched.serve(sleep=sleep, should_stop=lambda: next(stops))
    assert calls == [1]
    assert len(sleeps) == 2
    assert all(1.0 <= s <= 600.0 for s in sleeps)


def test_runlog_survives_a_torn_line(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "nested" / "runs.jsonl")
    assert log.recent() == []
    a = Attempt("j", MON, at(MON, 16), at(MON, 16, 1), "OK", "ok", {"n": 1})
    log.append(a)
    with log.path.open("a") as fh:
        fh.write('{"job": "j", "slot":\n')
    log.append(a)
    assert log.recent() == [a, a]
    assert log.recent(1, job="other") == []


def test_build_jobs_follows_settings() -> None:
    s = Settings(_env_file=None, schedule=ScheduleSettings(options_underlyings=[]))
    assert [j.name for j in build_jobs(s)] == ["instruments_sync", "candle_update"]
    s = Settings(_env_file=None)
    jobs = build_jobs(s)
    assert [(j.name, j.at.strftime("%H:%M")) for j in jobs] == [
        ("instruments_sync", "16:00"),
        ("candle_update", "16:05"),
        ("options_capture", "16:20"),
    ]


def test_schedule_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCHEDULE__OPTIONS_UNDERLYINGS", "nifty, finnifty")
    monkeypatch.setenv("SCHEDULE__INSTRUMENTS_TIME", "17:30")
    s = Settings(_env_file=None)
    assert s.schedule.options_underlyings == ["NIFTY", "FINNIFTY"]
    assert s.schedule.instruments_time == "17:30"
    monkeypatch.setenv("SCHEDULE__OPTIONS_UNDERLYINGS", '["BANKNIFTY"]')
    assert Settings(_env_file=None).schedule.options_underlyings == ["BANKNIFTY"]


# ------------------------------------------------------------------ jobs against fakes


def test_jobs_wait_for_a_kite_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from backtestlab.scheduler import jobs
    from backtestlab.services.common import ServiceError

    def logged_out() -> None:
        raise ServiceError("Not logged in to Kite", 409)

    monkeypatch.setattr("backtestlab.services.data.require_kite", logged_out)
    for fn in (
        jobs.instruments_sync,
        jobs.candle_update,
        lambda: jobs.options_capture(ScheduleSettings()),
    ):
        with pytest.raises(NotReadyError, match="Not logged in"):
            fn()


def test_jobs_run_the_services(monkeypatch: pytest.MonkeyPatch) -> None:
    from backtestlab.scheduler import jobs

    seen: list[Any] = []
    monkeypatch.setattr("backtestlab.services.data.require_kite", lambda: None)
    monkeypatch.setattr(
        "backtestlab.services.data.run_instruments_sync", lambda: {"synced": {"NSE": 3}}
    )

    def fetch(req: Any) -> dict[str, Any]:
        seen.append(req)
        return {"failed": 0, "done": 4, "message": "ok"}

    monkeypatch.setattr("backtestlab.services.data.run_fetch", fetch)
    assert jobs.instruments_sync() == {"synced": {"NSE": 3}}
    assert jobs.candle_update()["done"] == 4
    assert seen[0].update is True
    assert seen[0].timeframes == []

    def capture(underlying: str, **kw: Any) -> dict[str, Any]:
        seen.append((underlying, kw))
        return {"rows": 10, "failed": 1 if underlying == "BANKNIFTY" else 0}

    monkeypatch.setattr("backtestlab.services.data.run_option_capture", capture)
    cfg = ScheduleSettings(options_underlyings=["NIFTY"], options_expiries=3)
    assert jobs.options_capture(cfg)["NIFTY"]["rows"] == 10
    assert seen[-1][1]["expiries"] == 3
    with pytest.raises(RuntimeError, match="BANKNIFTY: 1 task"):
        jobs.options_capture(ScheduleSettings(options_underlyings=["NIFTY", "BANKNIFTY"]))

    monkeypatch.setattr(
        "backtestlab.services.data.run_fetch",
        lambda req: {"failed": 2, "message": "2 task(s) failed"},
    )
    with pytest.raises(RuntimeError, match="2 task"):
        jobs.candle_update()


def test_option_capture_one_underlying_failing_does_not_hide_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backtestlab.scheduler import jobs

    monkeypatch.setattr("backtestlab.services.data.require_kite", lambda: None)

    def capture(underlying: str, **kw: Any) -> dict[str, Any]:
        if underlying == "NIFTY":
            raise ValueError("no contracts")
        return {"rows": 1}

    monkeypatch.setattr("backtestlab.services.data.run_option_capture", capture)
    with pytest.raises(RuntimeError, match="NIFTY: no contracts"):
        jobs.options_capture(ScheduleSettings(options_underlyings=["NIFTY", "BANKNIFTY"]))


# ------------------------------------------------------------------ CLI


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from backtestlab.settings import get_settings

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'meta.db'}")
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def test_cli_list_history_and_unknown_job(cli_env: Path) -> None:
    runner = CliRunner()
    out = runner.invoke(app, ["schedule", "list"])
    assert out.exit_code == 0, out.output
    assert "instruments_sync" in out.output
    assert "never run" in out.output
    assert "No runs recorded" in runner.invoke(app, ["schedule", "history"]).output
    bad = runner.invoke(app, ["schedule", "run", "nope"])
    assert bad.exit_code == 1
    assert "Unknown job" in bad.output


def test_cli_run_without_a_login_is_skipped_and_logged(cli_env: Path) -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["schedule", "run", "candle_update"])
    assert res.exit_code == 1
    assert "SKIPPED" in res.output
    hist = runner.invoke(app, ["schedule", "history"]).output
    assert "candle_update" in hist
    assert "SKIPPED" in hist


def test_cli_serve_once(cli_env: Path) -> None:
    res = CliRunner().invoke(app, ["schedule", "serve", "--once"])
    assert res.exit_code in (0, 1)  # depends on the wall clock; it must not crash
