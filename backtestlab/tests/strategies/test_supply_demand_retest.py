"""Supply & Demand Retest: signals fire on the zone retest bar and never use future bars."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtestlab.core import registry
from backtestlab.core.interfaces import FrameSet
from backtestlab.core.market import IST_NAME
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.rules import COLUMNS

D1 = Timeframe.D1
# 20 choppy bars, base (20), demand impulse (21), retest holding the zone (22), then a drift up.
ROWS = [(100.0, 101.0, 99.0, 100.5 if i % 2 else 99.5) for i in range(20)] + [
    (100.0, 100.2, 99.8, 100.0),
    (100.0, 106.5, 100.0, 106.0),
    (106.0, 106.5, 100.1, 105.0),
    (105.0, 108.0, 104.0, 107.0),
]


def prepared(rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="D", tz=IST_NAME)
    bars = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)
    bars["volume"] = 1000.0
    # min_price 10 so the INR 100 fixture passes the price floor.
    strategy = registry.strategies.create("supply_demand_retest", {"min_price": 10})
    return strategy.prepare_frames(FrameSet(D1, {D1: bars}))


def test_entry_fires_on_first_retest_bar() -> None:
    entry = prepared(ROWS)[COLUMNS["entry_long"]].fillna(False)
    assert list(np.flatnonzero(entry.to_numpy(bool))) == [22]


def test_entry_is_causal_under_truncation() -> None:
    rng = np.random.default_rng(3)
    close = 100 + np.cumsum(rng.normal(0, 1.5, 300))
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, 0.3, 300)
    spread = rng.uniform(0.1, 1.5, 300)
    hi, lo = np.maximum(open_, close) + spread, np.minimum(open_, close) - spread
    rows = [
        (float(a), float(b), float(c), float(d))
        for a, b, c, d in zip(open_, hi, lo, close, strict=True)
    ]
    col = COLUMNS["entry_long"]
    full = prepared(rows)[col].fillna(False)
    assert full.sum() > 0
    for cut in (150, 220, 280):
        part = prepared(rows[:cut])[col].fillna(False)
        assert part.tolist() == full.iloc[:cut].tolist()
