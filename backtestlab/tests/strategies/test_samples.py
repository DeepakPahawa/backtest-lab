"""Every shipped strategy runs, trades, respects its exits and never looks ahead."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core import registry
from backtestlab.core.enums import ExitReason, Segment
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import RunResult, run_strategy
from backtestlab.sdk.testing import SYNTH, frames_from_h1, synthetic_h1
from backtestlab.tests.sdk.test_execution import FakeResolver, bars_for

H1, H4, D1, W1 = Timeframe.H1, Timeframe.H4, Timeframe.D1, Timeframe.W1
SAMPLES = [
    "sma_crossover",
    "rsi_mean_reversion",
    "price_vs_vwap",
    "mtf_trend_pullback",
    "pattern_breakout",
    "rsi_ema_pullback",
]


@pytest.fixture(scope="module")
def frames() -> dict[Timeframe, pd.DataFrame]:
    h1 = synthetic_h1(seed=3, cycle_bars=300, cycle_amp=0.15)
    return frames_from_h1(h1, [H1, H4, D1, W1])


def run(
    name: str,
    frames: dict[Timeframe, pd.DataFrame],
    params: dict[str, Any] | None = None,
    cut: pd.Timestamp | None = None,
    **kw: Any,
) -> RunResult:
    s = registry.strategies.create(name, params)
    plan = TimeframePlan.for_strategy(s, D1)
    use = {tf: frames[tf] for tf in plan.all}
    if cut is not None:
        use = {tf: f[pd.DatetimeIndex(f["bar_end"]) <= cut] for tf, f in use.items()}
    return run_strategy(s, SYNTH, use, timeframe=plan.primary, **kw)


def test_all_samples_are_listed() -> None:
    names = registry.strategies.names()
    for n in [*SAMPLES, "sma_crossover_future", "sma_crossover_option"]:
        assert n in names


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_runs_and_trades(name: str, frames: dict[Timeframe, pd.DataFrame]) -> None:
    res = run(name, frames)
    assert res.bars > 100
    assert res.trades, f"{name} made no trades on cyclical synthetic data"
    for t in res.trades:
        assert t.exit_time >= t.entry_time
        assert t.instrument == SYNTH.key


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_never_looks_ahead(name: str, frames: dict[Timeframe, pd.DataFrame]) -> None:
    """Cutting the data at T must not change any signal emitted before T."""
    full = run(name, frames)
    ends = pd.DatetimeIndex(frames[D1]["bar_end"])
    cut = ends[int(len(ends) * 0.6)]
    part = run(name, frames, cut=cut)
    before = [s for s in full.signals if pd.Timestamp(s.timestamp) < cut - pd.Timedelta(days=1)]
    assert before == part.signals[: len(before)]


def test_sma_crossover_params(frames: dict[Timeframe, pd.DataFrame]) -> None:
    with pytest.raises(ValidationError, match="fast must be shorter"):
        registry.strategies.create("sma_crossover", {"fast": 50, "slow": 20})
    longs = run("sma_crossover", frames)
    both = run("sma_crossover", frames, {"allow_short": True, "ma": "sma", "atr_stop": 2.0})
    assert {t.side.value for t in both.trades} == {"LONG", "SHORT"}
    assert {t.side.value for t in longs.trades} == {"LONG"}
    assert ExitReason.STOP_LOSS in {t.exit_reason for t in both.trades}


def test_price_vs_vwap_is_flat_every_night(frames: dict[Timeframe, pd.DataFrame]) -> None:
    for tf in ("1H", "4H"):
        res = run("price_vs_vwap", frames, {"timeframe": tf})
        assert res.timeframe is Timeframe.parse(tf)
        assert res.trades
        for t in res.trades:
            assert t.entry_time.date() == t.exit_time.date()
        assert ExitReason.END_OF_DAY in {t.exit_reason for t in res.trades}


def test_mtf_trend_pullback_uses_three_timeframes(frames: dict[Timeframe, pd.DataFrame]) -> None:
    s = registry.strategies.create("mtf_trend_pullback")
    assert (s.primary_timeframe(), s.required_timeframes()) == (H4, (D1, W1))
    res = run("mtf_trend_pullback", frames)
    assert {t.exit_reason for t in res.trades} <= {
        ExitReason.STOP_LOSS,
        ExitReason.TAKE_PROFIT,
        ExitReason.TIME_EXIT,
        ExitReason.END_OF_DATA,
    }


def test_pattern_breakout_trades_to_pattern_levels(frames: dict[Timeframe, pd.DataFrame]) -> None:
    res = run("pattern_breakout", frames, {"allow_short": True})
    assert res.signals
    for sig in res.signals:
        assert sig.reason in {
            "double_bottom",
            "inverse_head_and_shoulders",
            "double_top",
            "head_and_shoulders",
        }
        assert sig.stop_loss is not None
        assert sig.target is not None


def test_fno_versions_trade_derivatives_with_identical_signals(
    frames: dict[Timeframe, pd.DataFrame],
) -> None:
    under = frames[D1].iloc[:60]
    base = run_strategy(
        registry.strategies.create("sma_crossover", {"fast": 5, "slow": 10}),
        SYNTH,
        {D1: under},
        timeframe=D1,
    )
    common = {"resolver": FakeResolver(), "bars_for": bars_for(under)}
    fut = run_strategy(
        registry.strategies.create("sma_crossover_future", {"fast": 5, "slow": 10}),
        SYNTH,
        {D1: under},
        timeframe=D1,
        **common,
    )
    opt = run_strategy(
        registry.strategies.create("sma_crossover_option", {"fast": 5, "slow": 10}),
        SYNTH,
        {D1: under},
        timeframe=D1,
        **common,
    )
    assert base.signals == fut.signals == opt.signals
    assert all(t.segment is Segment.EQUITY for t in base.trades)
    assert fut.trades
    assert all(t.segment is Segment.FUTURES for t in fut.trades)
    assert opt.trades
    assert all(t.segment is Segment.OPTIONS for t in opt.trades)
