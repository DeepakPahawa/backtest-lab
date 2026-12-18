"""``stock_trend_ema``: EMA 9/26 cross + close > SMA 50 + RSI > 50, with a stop on every trade."""

from __future__ import annotations

import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import RunResult, run_strategy
from backtestlab.sdk.testing import SYNTH, synthetic_frames

D1 = Timeframe.D1


@pytest.fixture(scope="module")
def frame() -> pd.DataFrame:
    return synthetic_frames(D1, seed=3, cycle_bars=300, cycle_amp=0.15)[D1]


def run(frame: pd.DataFrame, **params: float) -> RunResult:
    s = registry.strategies.create("stock_trend_ema", {"min_turnover": 20_000_000, **params})
    plan = TimeframePlan.for_strategy(s, D1)
    return run_strategy(s, SYNTH, {D1: frame}, timeframe=plan.primary)


def test_defaults_are_the_requested_rule() -> None:
    s = registry.strategies.create("stock_trend_ema")
    assert (s.params.fast, s.params.slow, s.params.trend_len, s.params.rsi_min) == (9, 26, 50, 50)


def test_trades_long_only(frame: pd.DataFrame) -> None:
    res = run(frame)
    assert res.trades
    assert all(t.side.value == "LONG" for t in res.trades)


def test_declares_an_atr_stop() -> None:
    names = {type(r).__name__ for r in registry.strategies.create("stock_trend_ema").exits()}
    assert "AtrStop" in names


def test_entries_do_not_change_when_later_bars_are_cut(frame: pd.DataFrame) -> None:
    n = len(frame) * 3 // 4
    cutoff = frame.index[n - 1]
    full = [t.entry_time for t in run(frame).trades if t.entry_time < cutoff]
    cut = [t.entry_time for t in run(frame.iloc[:n]).trades if t.entry_time < cutoff]
    assert full
    assert full == cut
