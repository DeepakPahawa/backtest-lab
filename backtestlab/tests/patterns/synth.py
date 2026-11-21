"""Synthetic OHLCV bars drawn through waypoints, for pattern tests.

``path([(0, 100), (30, 130), ...])`` linearly interpolates the close between waypoints
(bar position, price); opens are the previous close and each bar gets a small wick. With
``noise`` > 0 a seeded random wiggle is added to the closes.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd

from backtestlab.core.market import IST_NAME


def path(
    waypoints: Sequence[tuple[int, float]],
    *,
    wick: float = 0.002,
    noise: float = 0.0,
    seed: int = 1,
    start: str = "2024-01-01",
    freq: str = "B",
    volume: float = 100_000.0,
    volume_at: dict[int, float] | None = None,
) -> pd.DataFrame:
    xs = [w[0] for w in waypoints]
    ys = [w[1] for w in waypoints]
    n = xs[-1] + 1
    close = np.interp(np.arange(n), xs, ys)
    if noise:
        close = close * (1 + np.random.default_rng(seed).normal(0, noise, n))
    open_ = np.r_[close[0], close[:-1]]
    hi = np.maximum(open_, close) * (1 + wick)
    lo = np.minimum(open_, close) * (1 - wick)
    vol = np.full(n, volume)
    for i, v in (volume_at or {}).items():
        vol[i] = v
    idx = pd.date_range(start, periods=n, freq=freq, tz=IST_NAME)
    return pd.DataFrame(
        {"open": open_, "high": hi, "low": lo, "close": close, "volume": vol}, index=idx
    )


def candles(
    rows: Sequence[tuple[float, float, float, float]],
    *,
    lead: int = 0,
    lead_trend: float = 0.0,
    start: str = "2024-01-01",
) -> pd.DataFrame:
    """Explicit (open, high, low, close) candles, optionally after ``lead`` trend bars that
    move by ``lead_trend`` per bar into the first row's open."""
    data: list[tuple[float, float, float, float]] = []
    if lead:
        first = rows[0][0]
        for k in range(lead, 0, -1):
            c = first - lead_trend * (k - 1)
            o = c - lead_trend
            data.append((o, max(o, c) + 0.2, min(o, c) - 0.2, c))
    data += list(rows)
    idx = pd.date_range(start, periods=len(data), freq="B", tz=IST_NAME)
    oa, ha, la, ca = (np.array(v, dtype=float) for v in zip(*data, strict=True))
    return pd.DataFrame(
        {"open": oa, "high": ha, "low": la, "close": ca, "volume": np.full(len(data), 1000.0)},
        index=idx,
    )
