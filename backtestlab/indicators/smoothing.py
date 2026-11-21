"""Vectorised moving averages shared by the indicator plugins.

All functions take a 1-D float array and return an array of the same length, NaN during
warm-up. Leading NaNs in the input (e.g. true range on the first bar) are skipped: the
average starts at the first valid value. NaNs after that are not supported.

``ema`` and ``rma`` are recursive, ``y[t] = y[t-1] + alpha * (x[t] - y[t-1])``. Both are
SEEDED with the simple mean of the first ``length`` valid values (placed on the last of those
bars), which is what TA-Lib, TradingView's ``ta.rma`` and Wilder's original definition do.
The alternative, seeding with the first value, gives different numbers for the first few
dozen bars and depends on how much history was loaded; an SMA seed makes the first output
independent of anything before it. The recursion itself runs in C via ``pandas.ewm``.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _first_valid(x: np.ndarray) -> int | None:
    valid = np.flatnonzero(~np.isnan(x))
    return int(valid[0]) if len(valid) else None


def sma(x: np.ndarray, length: int) -> np.ndarray:
    """Simple moving average; the first value is at the ``length``-th valid input."""
    out = pd.Series(x).rolling(length, min_periods=length).mean().to_numpy()
    return np.asarray(out, dtype=float)


def seeded_ewm(x: np.ndarray, length: int, alpha: float) -> np.ndarray:
    """Exponential smoothing with factor ``alpha``, seeded with the SMA of ``length`` values."""
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    first = _first_valid(x)
    if first is None or len(x) - first < length:
        return out
    seed_at = first + length - 1
    tail = x[seed_at:].copy()
    tail[0] = x[first : seed_at + 1].mean()
    out[seed_at:] = pd.Series(tail).ewm(alpha=alpha, adjust=False).mean().to_numpy()
    return out


def ema(x: np.ndarray, length: int) -> np.ndarray:
    """Exponential moving average, ``alpha = 2 / (length + 1)``, SMA-seeded."""
    return seeded_ewm(x, length, 2.0 / (length + 1.0))


def rma(x: np.ndarray, length: int) -> np.ndarray:
    """Wilder's moving average (RMA / SMMA), ``alpha = 1 / length``, SMA-seeded."""
    return seeded_ewm(x, length, 1.0 / length)
