"""``backtestlab backtest run``: stored bars -> trades with Zerodha charges, reconciled."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.store import ParquetStore
from backtestlab.sdk.testing import synthetic_h1
from backtestlab.settings import get_settings
from backtestlab.tests.mtf_fixtures import RELIANCE, daily_from_h1

runner = CliRunner()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    s = get_settings()
    st = ParquetStore(s.candles_dir, MetaDB(s.database_path))
    h1 = synthetic_h1(
        date(2021, 1, 4), date(2024, 6, 28), seed=3, base=2500.0, cycle_bars=300, cycle_amp=0.15
    )
    st.write(RELIANCE, Timeframe.D1, daily_from_h1(h1))
    yield tmp_path
    get_settings.cache_clear()


def test_backtest_run_explains_trades_and_writes_csv(env: Path) -> None:
    csv = env / "trades.csv"
    res = runner.invoke(
        app,
        [
            "backtest",
            "run",
            "rsi_mean_reversion",
            "RELIANCE",
            "--set",
            "trend_length=0",
            "--from",
            "2022-01-01",
            "--explain",
            "2",
            "--csv",
            str(csv),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "costs zerodha" in res.output
    assert "STT" in res.output
    assert "net " in res.output
    frame = pd.read_csv(csv)
    assert len(frame) > 2
    assert (frame["costs"] > 0).all()
    # every row reconciles: net = gross - entry charges - exit charges
    legs = [c for c in frame.columns if c.startswith(("entry_", "exit_"))]
    legs = [
        c
        for c in legs
        if c not in ("entry_time", "entry_price", "exit_time", "exit_price", "exit_reason")
    ]
    assert (frame["gross_pnl"] - frame[legs].sum(axis=1) - frame["net_pnl"]).abs().max() < 0.05


def test_backtest_run_json_and_bad_settings(env: Path) -> None:
    res = runner.invoke(app, ["backtest", "run", "sma_crossover", "RELIANCE", "--fast", "--json"])
    assert res.exit_code == 0, res.output
    out = json.loads(res.stdout)
    assert out["summary"]["trades"] == len(out["trades"])
    bad = runner.invoke(app, ["backtest", "run", "sma_crossover", "RELIANCE", "--mode", "nope"])
    assert bad.exit_code != 0
    assert "Invalid engine settings" in bad.output
