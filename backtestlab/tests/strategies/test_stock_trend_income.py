"""``stock_trend_income``: stop on every trade, liquidity guard, no lookahead."""

from __future__ import annotations

from typing import Any, cast

import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.enums import ExitReason
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import RunResult, run_strategy
from backtestlab.sdk.testing import SYNTH, synthetic_frames

D1 = Timeframe.D1
# Shorter windows than the defaults so the 3-year synthetic series produces trades.
LOOSE: dict[str, Any] = {
    "trend_fast": 20,
    "trend_slow": 100,
    "mom_len": 63,
    "breakout_len": 20,
    "vol_mult": 1.0,
}


@pytest.fixture(scope="module")
def frame() -> pd.DataFrame:
    return synthetic_frames(D1, seed=3, cycle_bars=300, cycle_amp=0.15)[D1]


def run(frame: pd.DataFrame, params: dict[str, Any] | None = None) -> RunResult:
    s = registry.strategies.create("stock_trend_income", {**LOOSE, **(params or {})})
    plan = TimeframePlan.for_strategy(s, D1)
    return run_strategy(s, SYNTH, {D1: frame}, timeframe=plan.primary)


def test_trades_and_every_exit_is_a_stop_or_trend_end(frame: pd.DataFrame) -> None:
    res = run(frame)
    assert res.trades
    allowed = {
        ExitReason.STOP_LOSS,
        ExitReason.TRAILING_STOP,
        ExitReason.TIME_EXIT,
        ExitReason.SIGNAL,
        ExitReason.END_OF_DATA,
    }
    assert {t.exit_reason for t in res.trades} <= allowed
    assert all(t.side.value == "LONG" for t in res.trades)


def test_declares_a_stop_and_a_trail() -> None:
    names = {type(r).__name__ for r in registry.strategies.create("stock_trend_income").exits()}
    assert {"AtrStop", "TrailingStop"} <= names


def test_stop_multiple_is_a_param() -> None:
    s = registry.strategies.create("stock_trend_income", {"stop_atr": 3.5})
    stop = next(r for r in s.exits() if type(r).__name__ == "AtrStop")
    assert cast(Any, stop).multiple == 3.5


def test_liquidity_floor_blocks_every_entry(frame: pd.DataFrame) -> None:
    assert run(frame).trades
    thin = frame.copy()  # same prices, 1% of the volume: ~2 crore a day, under the 10 crore floor
    thin["volume"] *= 0.01
    assert not run(thin).trades
    assert run(thin, {"min_turnover": 20_000_000}).trades
    penny = (
        frame.copy()
    )  # same shape, priced ~10-20 with 300x the volume (turnover well above the floor)
    penny[["open", "high", "low", "close"]] *= 0.01
    penny["volume"] *= 300
    assert not run(penny).trades
    assert run(penny, {"min_price": 10}).trades


def test_never_looks_ahead(frame: pd.DataFrame) -> None:
    full = run(frame)
    cut = frame.index[int(len(frame) * 0.6)]
    part = run(frame[frame.index <= cut])
    before = [s for s in full.signals if pd.Timestamp(s.timestamp) < cut - pd.Timedelta(days=1)]
    assert before == part.signals[: len(before)]
