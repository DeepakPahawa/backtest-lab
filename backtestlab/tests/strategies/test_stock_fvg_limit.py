"""`stock_fvg_limit`: registered, daily, trades on synthetic bars, and never looks ahead."""

from __future__ import annotations

import pandas as pd

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import RunResult, run_strategy
from backtestlab.sdk.testing import SYNTH, synthetic_frames

NAME = "stock_fvg_limit"
# Synthetic cycles are smooth, so the quality filters are loosened to get gaps at all.
LOOSE = {
    "trend_len": 20,
    "min_size_atr": 0.0,
    "displacement_atr": 0.0,
    "min_body_pct": 0.0,
    "bos_lookback": 0,
}


def run(cut: int | None = None) -> RunResult:
    strategy = registry.strategies.create(NAME, LOOSE)
    plan = TimeframePlan.for_strategy(strategy, Timeframe.D1)
    frames = synthetic_frames(plan.primary, plan.confirm, cycle_bars=300, cycle_amp=0.1)
    if cut is not None:
        frames = {tf: f.iloc[:cut] for tf, f in frames.items()}
    return run_strategy(strategy, SYNTH, frames, timeframe=plan.primary)


def test_is_registered_daily_with_a_level_stop() -> None:
    assert NAME in registry.strategies.names()
    s = registry.strategies.create(NAME)
    assert s.primary_timeframe() is Timeframe.D1
    assert "stop_level" in s.values  # type: ignore[attr-defined]


def test_trades_with_stops_under_the_gap() -> None:
    result = run()
    assert result.trades, "synthetic cycles should produce at least one FVG entry"
    for trade in result.trades:
        assert trade.exit_time >= trade.entry_time
    longs = [s for s in result.signals if s.side is not None and s.stop_loss is not None]
    assert longs, "entries carry the level stop"
    assert all(s.order_type.value == "LIMIT" and s.price for s in longs)


def test_never_looks_ahead() -> None:
    full = run()
    cut = int(full.bars * 0.6)
    part = run(cut)
    assert part.signals
    last = pd.Timestamp(part.signals[-1].timestamp)

    def key(sigs: list) -> list:  # type: ignore[type-arg]
        return [
            (s.timestamp, s.side, s.price, s.stop_loss)
            for s in sigs
            if pd.Timestamp(s.timestamp) <= last
        ]

    assert key(full.signals) == key(part.signals)
