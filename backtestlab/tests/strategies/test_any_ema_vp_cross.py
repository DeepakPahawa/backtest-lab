"""`any_ema_vp_cross`: registered, trades on synthetic bars, never looks ahead, and each
setup check only removes EMA crosses."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import RunResult, run_strategy
from backtestlab.sdk.rules import COLUMNS
from backtestlab.sdk.testing import SYNTH, synthetic_frames

NAME = "any_ema_vp_cross"
LOOSE = {"min_turnover": 0, "min_price": 0, "os_level": 100, "setup_bars": 20}


def frames(cut: int | None = None) -> dict[Timeframe, pd.DataFrame]:
    out = synthetic_frames(Timeframe.D1, (), cycle_bars=60, cycle_amp=0.08)
    return {tf: f.iloc[:cut] for tf, f in out.items()} if cut is not None else out


def run(params: dict[str, Any], cut: int | None = None) -> RunResult:
    strategy = registry.strategies.create(NAME, params)
    plan = TimeframePlan.for_strategy(strategy, Timeframe.D1)
    return run_strategy(strategy, SYNTH, frames(cut), timeframe=plan.primary)


def entries(params: dict[str, Any], cut: int | None = None) -> pd.Series:
    strategy = registry.strategies.create(NAME, params)
    bars = frames(cut)[Timeframe.D1]
    out = strategy.prepare_frames(FrameSet(Timeframe.D1, {Timeframe.D1: bars}))
    return out[COLUMNS["entry_long"]].astype(bool)


def test_is_registered_with_ema_9_26_defaults() -> None:
    assert NAME in registry.strategies.names()
    s = registry.strategies.create(NAME, {})
    assert (s.params.fast, s.params.slow, s.params.use_div, s.params.use_vp) == (9, 26, 1, 1)


def test_trades_and_exits_after_entry() -> None:
    result = run({**LOOSE, "use_div": 0, "vol_mult": 0})
    assert result.trades, "synthetic cycles should give EMA crosses out of value"
    for trade in result.trades:
        assert trade.exit_time >= trade.entry_time


def test_every_check_only_removes_crosses() -> None:
    crosses = entries({**LOOSE, "use_div": 0, "use_vp": 0, "vol_mult": 0})
    assert crosses.sum() > 0
    for extra in ({"use_div": 1}, {"use_vp": 1}, {"vol_mult": 1.5}):
        params = {**LOOSE, "use_div": 0, "use_vp": 0, "vol_mult": 0, **extra}
        got = entries(params)
        assert not (got & ~crosses).any(), extra  # never a buy that is not an EMA cross
        assert got.sum() <= crosses.sum()
    full = entries({**LOOSE, "use_div": 1, "use_vp": 1, "vol_mult": 1.5})
    assert not (full & ~crosses).any()


@pytest.mark.parametrize(
    "params",
    [
        {**LOOSE, "use_div": 0, "vol_mult": 0},
        # each check across the cut (no synthetic cross passes divergence and VP together;
        # tests/test_ema_vp_cross.py cuts every check's own series)
        {**LOOSE, "setup_bars": 40, "use_div": 1, "use_vp": 0, "vol_mult": 1.0},
    ],
)
@pytest.mark.parametrize("share", [0.6, 0.73])  # different months, cut mid-month
def test_never_looks_ahead(params: dict[str, Any], share: float) -> None:
    full = run(params)
    cut = int(full.bars * share)
    part = run(params, cut)
    assert part.signals
    last = pd.Timestamp(part.signals[-1].timestamp)
    assert [(s.timestamp, s.side) for s in full.signals if pd.Timestamp(s.timestamp) <= last] == [
        (s.timestamp, s.side) for s in part.signals
    ]


@pytest.mark.parametrize("cut", [300, 400, 455])  # mid-month cuts
def test_buy_column_with_every_check_is_the_same_on_cut_data(cut: int) -> None:
    params = {**LOOSE, "use_div": 1, "use_vp": 1, "vol_mult": 1.5}
    full, part = entries(params), entries(params, cut)
    pd.testing.assert_series_equal(part, full.iloc[:cut], check_names=False)
