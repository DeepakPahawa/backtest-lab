"""Acceptance: ``indicators list`` and ``indicators compute RELIANCE H4 RSI ...``."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import load_calendar
from backtestlab.data.db import MetaDB
from backtestlab.data.resampler import SeriesLoader
from backtestlab.data.store import ParquetStore
from backtestlab.indicators.rsi import RSI
from backtestlab.settings import get_settings
from backtestlab.tests.mtf_fixtures import RELIANCE, daily_from_h1, kite_h1

runner = CliRunner()


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ParquetStore]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    monkeypatch.delenv("PLUGINS_DIR", raising=False)
    get_settings.cache_clear()
    s = get_settings()
    st = ParquetStore(s.candles_dir, MetaDB(s.database_path))
    raw = kite_h1(date(2024, 1, 1), date(2024, 3, 28), load_calendar())
    st.write(RELIANCE, Timeframe.H1, raw)
    st.write(RELIANCE, Timeframe.D1, daily_from_h1(raw))
    yield st
    get_settings.cache_clear()


def invoke(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def test_list_shows_indicators_with_params() -> None:
    out = invoke("indicators", "list")
    for name in ("RSI", "VWAP", "SMA", "EMA", "ATR"):
        assert f"\n{name} " in f"\n{out}"
    assert "--length=14" in out
    assert "--source=close" in out
    assert "--source=hlc3" in out  # VWAP default
    assert "--anchor=auto" in out
    assert "--bands=()" in out
    assert "--overbought=70.0" in out


def test_list_json() -> None:
    out = invoke("indicators", "list", "--json")
    assert '"name": "vwap"' in out
    assert '"params_schema"' in out


def test_compute_reliance_h4_rsi(store: ParquetStore) -> None:
    out = invoke(
        "indicators", "compute", "RELIANCE", "H4", "RSI", "--length", "14", "--source", "hlc3"
    )
    assert "RSI(source=hlc3, length=14" in out
    assert "NSE:RELIANCE 4H" in out
    assert "13:15" in out
    assert "warm-up 14 bars" in out
    h4 = SeriesLoader(store).load(RELIANCE, Timeframe.H4)
    last = RSI.from_config({"length": 14, "source": "hlc3"}).compute(h4).iloc[-1]
    assert f"{last:.4f}" in out


def test_compute_vwap_with_bands_and_equals_syntax(store: ParquetStore) -> None:
    out = invoke("indicators", "compute", "RELIANCE", "1D", "vwap", "--bands=1,2", "--tail", "3")
    assert "upper_2" in out
    assert "lower_1" in out
    assert "anchor used: month" in out
    out = invoke(
        "indicators", "compute", "RELIANCE", "1H", "vwap",
        "--anchor", "custom_date", "--anchor-date", "2024-02-01",
    )  # fmt: skip
    assert "anchor=custom_date" in out


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["RSI", "--length", "0"], "--length"),
        (["RSI", "--colour", "red"], "--colour"),
        (["MACD"], "Unknown indicator 'macd'"),
        (["VWAP", "--anchor", "session"], "resets on every"),
    ],
)
def test_compute_errors(store: ParquetStore, args: list[str], message: str) -> None:
    tf = "1D" if "VWAP" in args else "4H"
    result = runner.invoke(app, ["indicators", "compute", "RELIANCE", tf, *args])
    assert result.exit_code == 1
    assert message in result.output


def test_compute_without_data(store: ParquetStore) -> None:
    result = runner.invoke(app, ["indicators", "compute", "TCS", "4H", "RSI"])
    assert result.exit_code == 1
    assert "No stored 1H data for NSE:TCS" in result.output
