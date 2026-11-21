from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backtestlab.core.market import IST_NAME
from backtestlab.patterns.pivots import (
    Pivot,
    PivotParams,
    confirmed_by,
    find_pivots,
    iter_snapshots,
)
from backtestlab.tests.patterns.synth import path

ZIG = [(0, 100), (10, 120), (20, 105), (30, 130), (40, 110)]


def random_bars(n: int = 600, seed: int = 5) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.015, n)))
    open_ = np.r_[100.0, close[:-1]]
    hi = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.005, n)))
    lo = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.005, n)))
    idx = pd.date_range("2020-01-01", periods=n, freq="B", tz=IST_NAME)
    return pd.DataFrame(
        {"open": open_, "high": hi, "low": lo, "close": close, "volume": 1.0}, index=idx
    )


def test_zigzag_finds_alternating_swings() -> None:
    bars = path(ZIG, wick=0.0)
    pivots = find_pivots(bars, PivotParams(threshold_pct=5, depth=1))
    assert [(p.index, p.kind) for p in pivots] == [
        (0, "low"),
        (10, "high"),
        (20, "low"),
        (30, "high"),
    ]
    assert [p.price for p in pivots] == pytest.approx([100, 120, 105, 130])


def test_zigzag_confirmation_waits_for_reversal_and_depth() -> None:
    bars = path(ZIG, wick=0.0)
    high = next(
        p for p in find_pivots(bars, PivotParams(threshold_pct=5, depth=1)) if p.index == 10
    )
    # 120 -> 105 over 10 bars falls 1.5/bar: the 5% (6.0) drop is reached on bar 14
    assert high.confirmed_index == 14
    assert high.confirmed_at == bars.index[14]
    deep = find_pivots(bars, PivotParams(threshold_pct=5, depth=8))
    assert next(p for p in deep if p.index == 10).confirmed_index == 18


def test_last_swing_is_unconfirmed() -> None:
    # the final leg falls only 3.8% from 130: not a pivot yet
    bars = path([*ZIG[:-1], (40, 125)], wick=0.0)
    assert [p.index for p in find_pivots(bars)] == [0, 10, 20]


def test_atr_threshold() -> None:
    bars = path(ZIG, wick=0.01)
    pct = find_pivots(bars, PivotParams(threshold_pct=50))
    atr = find_pivots(bars, PivotParams(threshold_atr=2.0, atr_length=5))
    assert pct == []
    assert [p.index for p in atr][:4] == [0, 10, 20, 30]


def test_fractal_pivots_confirm_depth_bars_later() -> None:
    bars = path(ZIG, wick=0.0)
    pivots = find_pivots(bars, PivotParams(method="fractal", depth=3))
    assert [(p.index, p.kind, p.confirmed_index) for p in pivots] == [
        (10, "high", 13),
        (20, "low", 23),
        (30, "high", 33),
    ]


@pytest.mark.parametrize("method", ["zigzag", "fractal"])
def test_pivots_never_use_future_bars(method: str) -> None:
    """Pivots found on history cut at bar k are exactly the full run's pivots confirmed by k."""
    bars = random_bars()
    params = PivotParams(method=method, depth=4, threshold_pct=4)
    full = find_pivots(bars, params)
    assert all(p.confirmed_index >= p.index + 1 for p in full)
    for k in (50, 150, 333, 599):
        assert find_pivots(bars.iloc[: k + 1], params) == confirmed_by(full, k)


def test_snapshots_merge_same_kind_causally() -> None:
    ts = pd.Timestamp("2024-01-01", tz=IST_NAME)

    def pv(i: int, price: float, kind: str) -> Pivot:
        return Pivot(i, ts, price, kind, i + 2, ts)  # type: ignore[arg-type]

    seq = [pv(0, 10, "high"), pv(3, 5, "low"), pv(5, 12, "low"), pv(7, 4, "low"), pv(9, 11, "high")]
    snaps = [[(p.index, p.price) for p in s] for s in iter_snapshots(seq)]
    assert snaps == [
        [(0, 10)],
        [(0, 10), (3, 5)],
        [(0, 10), (7, 4)],  # the higher low at 5 is dropped; the lower one at 7 replaces 3
        [(0, 10), (7, 4), (9, 11)],
    ]
