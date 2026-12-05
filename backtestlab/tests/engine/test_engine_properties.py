"""Engine-wide guarantees: no lookahead, the fast path matches the event loop, and parallel
runs are deterministic."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.backtester import Backtester, BacktestResult, EngineConfig
from backtestlab.sdk.testing import SYNTH, frames_from_h1, synthetic_frames, synthetic_h1

D1 = Timeframe.D1


def frames(seed: int) -> dict[Timeframe, pd.DataFrame]:
    return synthetic_frames(D1, seed=seed, cycle_bars=180, cycle_amp=0.06)


def run(name: str, data: Any, params: dict[str, Any] | None = None, **kw: Any) -> BacktestResult:
    fast = kw.pop("fast", False)
    strategy = registry.strategies.create(name, params or {})
    return Backtester(EngineConfig(**kw)).run(strategy, data, timeframe=D1, fast=fast)


def dump(res: BacktestResult) -> list[dict[str, Any]]:
    return [t.model_dump(mode="json") for t in res.trades]


# --------------------------------------------------------------------------- no lookahead


@pytest.mark.parametrize("name", ["rsi_mean_reversion", "sma_crossover"])
def test_future_bars_never_change_past_decisions(name: str) -> None:
    """Rewrite every bar after k: signals up to bar k-1 and trades closed by then must be
    identical, and so must the equity curve up to bar k-1."""
    full = frames(5)
    bars_ = full[D1]
    k = int(len(bars_) * 0.6)
    rng = np.random.default_rng(0)
    scramble = bars_.copy()
    factor = np.exp(np.cumsum(rng.normal(0, 0.03, len(bars_) - k)))
    for c in ("open", "high", "low", "close"):
        scramble.loc[scramble.index[k:], c] = bars_[c].iloc[k:].to_numpy() * factor
    a = run(name, [(SYNTH, full)])
    b = run(name, [(SYNTH, {D1: scramble})])
    cut = bars_.index[k - 1]
    assert [s for s in a.signals if s.timestamp <= cut] == [
        s for s in b.signals if s.timestamp <= cut
    ]
    closed_a = [t for t in dump(a) if pd.Timestamp(t["exit_time"]) <= cut]
    closed_b = [t for t in dump(b) if pd.Timestamp(t["exit_time"]) <= cut]
    assert closed_a == closed_b
    assert len(closed_a) > 0
    pd.testing.assert_series_equal(a.equity.loc[:cut], b.equity.loc[:cut])


def test_no_lookahead_across_timeframes() -> None:
    """A 4H strategy confirming on D1: scrambling the 1H bars after a cut changes nothing
    decided before it (a forming D1 bar is never visible)."""
    h1 = synthetic_h1(seed=11, cycle_bars=400, cycle_amp=0.08)
    k = int(len(h1) * 0.6)
    scramble = h1.copy()
    factor = np.exp(np.cumsum(np.random.default_rng(1).normal(0, 0.01, len(h1) - k)))
    for c in ("open", "high", "low", "close"):
        scramble.loc[scramble.index[k:], c] = h1[c].iloc[k:].to_numpy() * factor
    tfs = (Timeframe.H4, D1)
    a = run("rsi_ema_pullback", [(SYNTH, frames_from_h1(h1, tfs))])
    b = run("rsi_ema_pullback", [(SYNTH, frames_from_h1(scramble, tfs))])
    h4 = frames_from_h1(h1, tfs)[Timeframe.H4]
    # the last 4H bar that ends before the first scrambled 1H bar starts
    cut = h4.index[h4["bar_end"] <= h1.index[k]][-1]
    assert [s for s in a.signals if s.timestamp <= cut] == [
        s for s in b.signals if s.timestamp <= cut
    ]
    assert len([s for s in a.signals if s.timestamp <= cut]) > 0
    closed = [t for t in dump(a) if pd.Timestamp(t["exit_time"]) <= cut]
    assert closed == [t for t in dump(b) if pd.Timestamp(t["exit_time"]) <= cut]


def test_truncated_history_gives_the_same_early_trades() -> None:
    full = frames(9)
    k = 400
    short = {D1: full[D1].iloc[:k]}
    a = run("rsi_mean_reversion", [(SYNTH, full)])
    b = run("rsi_mean_reversion", [(SYNTH, short)])
    cut = full[D1].index[k - 2]  # bar k-1 is the truncated run's forced END_OF_DATA bar
    assert [t for t in dump(a) if pd.Timestamp(t["exit_time"]) <= cut] == [
        t for t in dump(b) if pd.Timestamp(t["exit_time"]) <= cut
    ]


# --------------------------------------------------------------------------- fast path


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
@pytest.mark.parametrize(
    ("params", "cfg"),
    [
        ({"fast": 10, "slow": 30, "ma": "sma"}, {}),
        ({"fast": 20, "slow": 50, "ma": "ema"}, {"slippage_model": "pct"}),
        ({"fast": 5, "slow": 20}, {"sizer": "pct_equity", "sizer_params": {"pct": 40}}),
        ({"fast": 15, "slow": 40}, {"sizer": "fixed_capital", "cost_model": "none"}),
    ],
)
def test_fast_path_matches_the_event_loop(
    seed: int, params: dict[str, Any], cfg: dict[str, Any]
) -> None:
    data = [(SYNTH, frames(seed))]
    slow = run("sma_crossover", data, params, **cfg)
    fast = run("sma_crossover", data, params, fast=True, **cfg)
    assert fast.fast_path
    assert not slow.fast_path
    assert len(slow.trades) > 3
    assert dump(fast) == dump(slow)
    pd.testing.assert_series_equal(fast.equity, slow.equity, check_exact=False, rtol=1e-9)


def test_fast_path_falls_back_when_unsupported() -> None:
    data = [(SYNTH, frames(1))]
    res = run("sma_crossover", data, {"atr_stop": 2.0}, fast=True)
    assert not res.fast_path  # an ATR stop needs the event loop
    res = run("rsi_mean_reversion", data, fast=True)
    assert not res.fast_path


# --------------------------------------------------------------------------- parallel


def _universe(n: int) -> list[tuple[Instrument, dict[Timeframe, pd.DataFrame]]]:
    out = []
    for k in range(n):
        inst = SYNTH.model_copy(update={"tradingsymbol": f"S{k}", "instrument_token": 100 + k})
        out.append((inst, frames(20 + k)))
    return out


def test_parallel_isolated_runs_match_serial_in_order() -> None:
    data = _universe(4)
    serial = run("sma_crossover", data, {"fast": 10, "slow": 30})
    parallel = run("sma_crossover", data, {"fast": 10, "slow": 30}, workers=3)
    assert list(parallel.per_symbol) == [f"NSE:S{k}" for k in range(4)]
    assert dump(parallel) == dump(serial)
    pd.testing.assert_series_equal(parallel.equity, serial.equity)


def test_portfolio_mode_is_deterministic() -> None:
    data = _universe(4)
    kw = {
        "mode": "portfolio",
        "max_positions": 2,
        "sizer": "pct_equity",
        "sizer_params": {"pct": 50},
    }
    a = run("sma_crossover", data, {"fast": 10, "slow": 30}, **kw)
    b = run("sma_crossover", list(data), {"fast": 10, "slow": 30}, **kw)
    assert dump(a) == dump(b)
    open_counts = _max_concurrent(a)
    assert open_counts <= 2
    assert len({t.instrument for t in a.trades}) > 1


def _max_concurrent(res: BacktestResult) -> int:
    events = []
    for t in res.trades:
        events += [(t.entry_time, 1), (t.exit_time, -1)]
    events.sort(key=lambda e: (e[0], e[1]))  # exits before entries at the same open
    cur = peak = 0
    for _, d in events:
        cur += d
        peak = max(peak, cur)
    return peak
