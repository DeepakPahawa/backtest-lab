"""End-to-end CLI flow against a fake Kite: login, sync, fetch, update, check, read back."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from kiteconnect import exceptions as kex
from typer.testing import CliRunner

from backtestlab.cli import data_cmds
from backtestlab.cli.main import app
from backtestlab.core.enums import Exchange
from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.data import kite_auth
from backtestlab.data.sources.store import StoreDataSource
from backtestlab.settings import get_settings
from backtestlab.tests.data.fakes import FakeKite

runner = CliRunner()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeKite]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    monkeypatch.setenv("KITE_API_KEY", "key")
    monkeypatch.setenv("KITE_API_SECRET", "secret")
    monkeypatch.delenv("KITE_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("PLUGINS_DIR", raising=False)
    monkeypatch.setenv("KITE_HIST_RATE", "1000")
    get_settings.cache_clear()
    fake = FakeKite()
    monkeypatch.setattr(kite_auth, "_default_factory", lambda **kw: fake_with(fake, **kw))
    uni = tmp_path / "store" / "universes"
    uni.mkdir(parents=True)
    (uni / "TEST2.txt").write_text("# test\nRELIANCE\nTCS\n")
    yield fake
    get_settings.cache_clear()


def fake_with(fake: FakeKite, **kw: object) -> FakeKite:
    fake.access_token = kw.get("access_token")  # type: ignore[assignment]
    return fake


def invoke(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def test_full_flow(env: FakeKite, tmp_path: Path) -> None:
    out = invoke(
        "kite",
        "login",
        "--request-token",
        "http://127.0.0.1:5000/kite/callback?status=success&request_token=r1",
    )
    assert "Logged in as AB1234" in out
    assert "at-r1" not in out
    assert "status=valid" in invoke("kite", "status")

    out = invoke("data", "instruments", "sync", "--exchanges", "NSE,NFO")
    assert "NSE: 3 instruments" in out

    out = invoke(
        "data",
        "fetch",
        "--universe",
        "TEST2",
        "--interval",
        "day",
        "--from",
        "2020-01-01",
        "--to",
        "2024-12-31",
    )
    assert "2 task(s) ok" in out
    out = invoke(
        "data",
        "fetch",
        "--symbols",
        "RELIANCE,TCS",
        "--interval",
        "60minute",
        "--from",
        "2023-01-01",
        "--to",
        "2024-12-31",
    )
    assert "2 task(s) ok" in out
    calls = len(env.calls)
    assert calls == 2 + 4

    # Re-running the same fetch asks Kite for nothing.
    out = invoke(
        "data",
        "fetch",
        "--universe",
        "TEST2",
        "--interval",
        "day",
        "--from",
        "2020-01-01",
        "--to",
        "2024-12-31",
    )
    assert "Nothing to fetch" in out
    assert len(env.calls) == calls

    src = StoreDataSource()
    rel = next(i for i in src.get_instruments(Exchange.NSE) if i.tradingsymbol == "RELIANCE")
    before = src.get_history(
        rel, Timeframe.D1, datetime(2019, 1, 1, tzinfo=IST), datetime(2030, 1, 1, tzinfo=IST)
    )
    assert len(before) > 1200

    out = invoke("data", "update")
    assert "4 task(s) ok" in out  # one tail request per stored series
    after = src.get_history(
        rel, Timeframe.D1, datetime(2019, 1, 1, tzinfo=IST), datetime(2030, 1, 1, tzinfo=IST)
    )
    assert not after.index.has_duplicates
    assert len(after) >= len(before)

    out = invoke("data", "check")
    assert "Checked 4 series: 0 error(s)" in out

    out = invoke("data", "ls")
    assert "NSE:RELIANCE" in out
    assert "1H" in out
    assert "(1" in invoke("data", "show", "TCS", "--tail", "3")
    for interval, n_hint in (
        ("4H", "built from 1H"),
        ("1W", "built from 1D"),
        ("1M", "built from 1D"),
    ):
        out = invoke("data", "show", "RELIANCE", "--interval", interval, "--tail", "2")
        assert n_hint in out
        assert "bar_end" in out
    out = invoke("data", "show", "RELIANCE", "--interval", "4H", "--tail", "2")
    assert "13:15:00" in out
    out = invoke("data", "sql", "SELECT count(DISTINCT symbol) AS n FROM candles")
    assert "2" in out


def test_token_expiry_exit_code(env: FakeKite) -> None:
    invoke("kite", "login", "--request-token", "r1")
    invoke("data", "instruments", "sync", "--exchanges", "NSE")
    env.fail_on = {1: kex.TokenException("Incorrect `api_key` or `access_token`.", code=403)}
    result = runner.invoke(
        app,
        ["data", "fetch", "--symbols", "RELIANCE", "--from", "2024-01-01", "--to", "2024-02-01"],
    )
    assert result.exit_code == 2
    assert "backtestlab kite login" in result.output
    jobs = invoke("data", "jobs")
    assert "interrupted" in jobs
    job_id = jobs.split()[0]
    out = invoke("data", "fetch", "--resume", job_id)
    assert "1 task(s) ok" in out


def test_not_logged_in(env: FakeKite) -> None:
    result = runner.invoke(app, ["data", "instruments", "sync"])
    assert result.exit_code == 2
    assert "Not logged in" in result.output


def test_missing_symbols_warned(env: FakeKite) -> None:
    invoke("kite", "login", "--request-token", "r1")
    invoke("data", "instruments", "sync", "--exchanges", "NSE")
    result = runner.invoke(
        app,
        [
            "data",
            "fetch",
            "--symbols",
            "RELIANCE,NOPE",
            "--from",
            "2024-01-01",
            "--to",
            "2024-01-31",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "NOPE" in result.output


def test_limits_and_universe(env: FakeKite) -> None:
    out = invoke("data", "limits", "--set", "minute=30")
    assert "minute     30 days" in out
    out = invoke("data", "universe", "show", "NIFTY50")
    assert "(50 symbols)" in out
    assert "RELIANCE" in out


def test_import_vendor_options(env: FakeKite, tmp_path: Path) -> None:
    csv = tmp_path / "opt.csv"
    csv.write_text(
        "Date,Time,Open,High,Low,Close,Volume,Open Interest\n"
        "2023-11-01,09:15:00,100,105,99,104,1500,20000\n"
        "2023-11-01,09:16:00,104,106,103,105,900,20100\n"
    )
    out = invoke(
        "data",
        "import",
        str(csv),
        "--symbol",
        "NIFTY23NOV19000CE",
        "--expiry",
        "2023-11-30",
        "--strike",
        "19000",
        "--option-type",
        "CE",
        "--underlying",
        "NIFTY",
    )
    assert "Imported 2 bars into NFO:NIFTY23NOV19000CE 1min" in out
    ctx = data_cmds._ctx()
    info = ctx.store.series_info("NFO:NIFTY23NOV19000CE", Timeframe.M1)
    assert info is not None
    assert info.source == "import"
    assert info.adjustment == "raw"
    df = ctx.store.read(info.instrument, Timeframe.M1)
    assert df["oi"].tolist() == [20000.0, 20100.0]
    assert df.index[0] == datetime(2023, 11, 1, 9, 15, tzinfo=IST)


def test_fetch_before_instrument_sync(env: FakeKite) -> None:
    result = runner.invoke(app, ["data", "fetch", "--symbols", "RELIANCE"])
    assert result.exit_code == 1
    assert "instruments sync" in result.output
