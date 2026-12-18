"""The scheduled jobs against a fake Kite: real services, real store, real run log."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core.enums import Exchange
from backtestlab.core.market import IST
from backtestlab.data import kite_auth
from backtestlab.scheduler import JobSpec, RunLog, Scheduler, build_jobs
from backtestlab.services.data import option_contracts
from backtestlab.settings import get_settings
from backtestlab.tests.data.fakes import FakeKite

runner = CliRunner()


@pytest.fixture
def kite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeKite]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    monkeypatch.setenv("KITE_API_KEY", "key")
    monkeypatch.setenv("KITE_API_SECRET", "secret")
    monkeypatch.setenv("KITE_HIST_RATE", "1000")
    monkeypatch.setenv("SCHEDULE__OPTIONS_UNDERLYINGS", "NIFTY")
    # Optional jobs a developer may have switched on in their own env file stay off here.
    monkeypatch.setenv("SCHEDULE__TREND_ALERTS", "false")
    monkeypatch.setenv("LIVE__ENABLED", "false")
    monkeypatch.delenv("KITE_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("PLUGINS_DIR", raising=False)
    get_settings.cache_clear()
    fake = FakeKite()

    def factory(**kw: object) -> FakeKite:
        fake.access_token = kw.get("access_token")  # type: ignore[assignment]
        return fake

    monkeypatch.setattr(kite_auth, "_default_factory", factory)
    # the fake contracts expire in November 2024: pretend it is then
    pretend = datetime(2024, 11, 21, 16, 30, tzinfo=IST)
    monkeypatch.setattr("backtestlab.services.data.now_ist", lambda: pretend)
    monkeypatch.setattr("backtestlab.cli.data_cmds.now_ist", lambda: pretend)
    yield fake
    get_settings.cache_clear()


def login() -> None:
    res = runner.invoke(app, ["kite", "login", "--request-token", "r1"])
    assert res.exit_code == 0, res.output


def scheduler(tmp_path: Path) -> Scheduler:
    from backtestlab.data.calendar import load_calendar

    s = get_settings()
    return Scheduler(
        build_jobs(s), load_calendar(), RunLog(tmp_path / "runs.jsonl"), retries=1, retry_minutes=15
    )


def job(sched: Scheduler, name: str) -> JobSpec:
    return next(j for j in sched.jobs if j.name == name)


def test_without_a_login_every_job_is_skipped_not_failed(kite: FakeKite, tmp_path: Path) -> None:
    sched = scheduler(tmp_path)
    for j in sched.jobs:
        a = sched.run_job(j)
        assert a.status == "SKIPPED", a
        assert "kite" in a.message.lower()
    assert kite.calls == []


def test_the_daily_sequence_syncs_updates_and_captures(kite: FakeKite, tmp_path: Path) -> None:
    login()
    sched = scheduler(tmp_path)

    sync = sched.run_job(job(sched, "instruments_sync"))
    assert sync.status == "OK", sync.message
    assert sync.detail["synced"]["NSE"] == 3

    # Store some daily candles first; `candle_update` tops them up.
    args = "data fetch --symbols RELIANCE --interval day --from 2024-01-01 --to 2024-10-31"
    fetch = runner.invoke(app, args.split())
    assert fetch.exit_code == 0, fetch.output
    update = sched.run_job(job(sched, "candle_update"))
    assert update.status == "OK", update.message
    assert update.detail["done"] >= 1
    assert update.detail["rows"] > 0

    cap = sched.run_job(job(sched, "options_capture"))
    assert cap.status == "OK", cap.message
    nifty = cap.detail["NIFTY"]
    assert nifty["contracts"] == 2  # the 24000 CE and PE of the nearest expiry
    assert nifty["rows"] > 0, nifty
    assert nifty["expiries"] == ["2024-11-28"]

    from backtestlab.cli.data_cmds import _ctx

    stored = {i.instrument.tradingsymbol for i in _ctx().store.list_series()}
    assert {"NIFTY24NOV24000CE", "NIFTY24NOV24000PE"} <= stored
    assert [a.status for a in sched.runlog.recent()] == ["OK", "OK", "OK"]


def test_option_capture_without_a_live_chain_asks_for_a_sync(
    kite: FakeKite, tmp_path: Path
) -> None:
    login()
    sched = scheduler(tmp_path)
    a = sched.run_job(job(sched, "options_capture"))  # master never synced
    assert a.status == "SKIPPED"
    assert "instrument master" in a.message


def test_option_contracts_picks_nearest_expiries_and_strike_band(
    kite: FakeKite, tmp_path: Path
) -> None:
    login()
    runner.invoke(app, ["data", "instruments", "sync", "--exchanges", "NFO"])
    from backtestlab.cli.data_cmds import _ctx

    master = _ctx().master
    chosen, live = option_contracts(master, "nifty", today=date(2024, 11, 1))
    assert (len(chosen), live) == (2, [date(2024, 11, 28)])
    none, live2 = option_contracts(master, "NIFTY", today=date(2024, 12, 1))
    assert (none, live2) == ([], [])
    banded, _ = option_contracts(
        master, "NIFTY", today=date(2024, 11, 1), min_strike=24500, exchange=Exchange.NFO
    )
    assert banded == []


def test_cli_capture_options_still_works_after_the_refactor(kite: FakeKite) -> None:
    login()
    runner.invoke(app, ["data", "instruments", "sync", "--exchanges", "NFO"])
    res = runner.invoke(app, ["data", "capture-options", "--underlying", "NIFTY"])
    assert res.exit_code == 0, res.output
    assert "2 contracts, expiries 2024-11-28" in res.output
    assert "2 task(s) ok" in res.output
    missing = runner.invoke(app, ["data", "capture-options", "--underlying", "BANKNIFTY"])
    assert missing.exit_code == 1
    assert "No live NFO options on BANKNIFTY" in missing.output
