"""`stock_fvg_retest`: registered, trades on synthetic bars, and never looks ahead."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import RunResult, run_strategy
from backtestlab.sdk.testing import SYNTH, synthetic_frames


def run(cut: int | None = None) -> RunResult:
    strategy = registry.strategies.create(
        "stock_fvg_retest", {"trend_len": 20, "min_size_atr": 0.0}
    )
    plan = TimeframePlan.for_strategy(strategy, Timeframe.D1)
    frames = synthetic_frames(plan.primary, plan.confirm, cycle_bars=300, cycle_amp=0.1)
    if cut is not None:
        frames = {tf: f.iloc[:cut] for tf, f in frames.items()}
    return run_strategy(strategy, SYNTH, frames, timeframe=plan.primary)


def test_fvg_retest_is_registered() -> None:
    assert "stock_fvg_retest" in registry.strategies.names()


def test_fvg_retest_trades_and_exits_after_entry() -> None:
    result = run()
    assert result.bars > 0
    assert result.trades, "synthetic cycles should produce at least one gap retest"
    for trade in result.trades:
        assert trade.exit_time >= trade.entry_time


def test_fvg_retest_never_looks_ahead() -> None:
    full = run()
    cut = int(full.bars * 0.6)
    part = run(cut)
    last = pd.Timestamp(part.signals[-1].timestamp) if part.signals else None
    assert last is not None
    before = [s for s in full.signals if pd.Timestamp(s.timestamp) < last]
    assert [(s.timestamp, s.side) for s in before] == [
        (s.timestamp, s.side) for s in part.signals if pd.Timestamp(s.timestamp) < last
    ]
    assert np.isfinite(full.bars)


def test_green_retest_is_registered_and_only_adds_the_colour_rule() -> None:
    assert "stock_fvg_green_retest" in registry.strategies.names()
    base = registry.strategies.create("stock_fvg_retest", {})
    green = registry.strategies.create("stock_fvg_green_retest", {})
    assert "green_candles=1" in green.texts["entry_long"]
    assert green.texts["entry_long"].replace(", green_candles=1", "") == base.texts["entry_long"]


def test_green_retest_runs_on_synthetic_bars() -> None:
    strategy = registry.strategies.create(
        "stock_fvg_green_retest", {"trend_len": 20, "min_size_atr": 0.0}
    )
    plan = TimeframePlan.for_strategy(strategy, Timeframe.D1)
    frames = synthetic_frames(plan.primary, plan.confirm, cycle_bars=300, cycle_amp=0.1)
    result = run_strategy(strategy, SYNTH, frames, timeframe=plan.primary)
    assert result.bars > 0
