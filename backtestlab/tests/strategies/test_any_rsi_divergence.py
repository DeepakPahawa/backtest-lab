"""`any_rsi_divergence`: registered, trades on synthetic bars, and never looks ahead."""

from __future__ import annotations

import pandas as pd

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import RunResult, run_strategy
from backtestlab.sdk.testing import SYNTH, synthetic_frames

PARAMS = {"min_turnover": 0, "min_price": 0, "os_level": 100, "use_hidden": 1}


def run(cut: int | None = None) -> RunResult:
    strategy = registry.strategies.create("any_rsi_divergence", PARAMS)
    plan = TimeframePlan.for_strategy(strategy, Timeframe.D1)
    frames = synthetic_frames(plan.primary, plan.confirm, cycle_bars=60, cycle_amp=0.08)
    if cut is not None:
        frames = {tf: f.iloc[:cut] for tf, f in frames.items()}
    return run_strategy(strategy, SYNTH, frames, timeframe=plan.primary)


def test_is_registered() -> None:
    assert "any_rsi_divergence" in registry.strategies.names()


def test_trades_and_exits_after_entry() -> None:
    result = run()
    assert result.trades, "synthetic cycles should produce at least one divergence entry"
    for trade in result.trades:
        assert trade.exit_time >= trade.entry_time


def test_never_looks_ahead() -> None:
    full = run()
    cut = int(full.bars * 0.6)
    part = run(cut)
    assert part.signals
    last = pd.Timestamp(part.signals[-1].timestamp)
    assert [(s.timestamp, s.side) for s in full.signals if pd.Timestamp(s.timestamp) <= last] == [
        (s.timestamp, s.side) for s in part.signals
    ]
