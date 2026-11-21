"""Swing points (pivots): the foundation every chart pattern is built on.

Two methods:

* ``zigzag`` - a swing high is locked once price falls ``threshold`` below it (and a swing low
  once price rises ``threshold`` above it). The threshold is a percentage of price
  (``threshold_pct``) or a multiple of ATR (``threshold_atr``, which wins when set).
  Pivots strictly alternate high / low and are never revised.
* ``fractal`` - bar ``i`` is a swing high when its high is the highest of the ``depth`` bars
  on each side (lows likewise).

**No lookahead.** A pivot is only known some bars after its extreme. Each :class:`Pivot`
carries ``confirmed_index`` / ``confirmed_at``: the first bar at whose close the pivot is
known. For zigzag that is the later of the bar where the reversal threshold was crossed and
``index + depth``; for fractals it is ``index + depth``. Anything simulating a live run must
only use pivots with ``confirmed_index <= current bar`` (see :func:`confirmed_by` and
:func:`iter_snapshots`).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.interfaces import Params
from backtestlab.indicators.smoothing import rma

PivotKind = Literal["high", "low"]


class PivotParams(Params):
    method: Literal["zigzag", "fractal"] = Field(default="zigzag", description="Pivot method")
    depth: int = Field(
        default=3,
        ge=1,
        description="zigzag: min bars from pivot to confirmation; fractal: bars on each side",
    )
    threshold_pct: float = Field(default=5.0, gt=0, description="zigzag reversal, % of price")
    threshold_atr: float | None = Field(
        default=None, gt=0, description="zigzag reversal in ATRs (overrides threshold_pct)"
    )
    atr_length: int = Field(default=14, ge=1, description="ATR length for threshold_atr")


@dataclass(frozen=True, slots=True)
class Pivot:
    index: int
    """Bar position of the extreme."""
    timestamp: pd.Timestamp
    price: float
    kind: PivotKind
    confirmed_index: int
    """First bar at whose close this pivot is known."""
    confirmed_at: pd.Timestamp

    @property
    def is_high(self) -> bool:
        return self.kind == "high"


def true_range_atr(bars: pd.DataFrame, length: int) -> np.ndarray:
    high, low, close = (bars[c].to_numpy(dtype=float) for c in ("high", "low", "close"))
    prev = np.r_[np.nan, close[:-1]]
    tr = np.fmax(high - low, np.fmax(np.abs(high - prev), np.abs(low - prev)))
    tr[0] = high[0] - low[0] if len(tr) else np.nan
    return rma(tr, length)


def find_pivots(bars: pd.DataFrame, params: PivotParams | None = None) -> list[Pivot]:
    """All pivots of ``bars``, ordered by ``confirmed_index`` (== by ``index``)."""
    p = params or PivotParams()
    if len(bars) == 0:
        return []
    if p.method == "fractal":
        return _fractal(bars, p.depth)
    return _zigzag(bars, p)


def confirmed_by(pivots: Sequence[Pivot], index: int) -> list[Pivot]:
    """Pivots known at the close of bar ``index``."""
    return [pv for pv in pivots if pv.confirmed_index <= index]


def iter_snapshots(pivots: Sequence[Pivot], keep: int = 12) -> Iterator[tuple[Pivot, ...]]:
    """The alternating pivot sequence as known after each new confirmation (last ``keep``).

    Same-kind neighbours (possible with fractals) are merged causally: a later, more extreme
    pivot replaces the earlier one from its own confirmation onwards; a less extreme one is
    dropped. Zigzag pivots already alternate, so they pass through unchanged.
    """
    seq: list[Pivot] = []
    for pv in sorted(pivots, key=lambda x: (x.confirmed_index, x.index)):
        if seq and seq[-1].kind == pv.kind:
            last = seq[-1]
            better = pv.price > last.price if pv.is_high else pv.price < last.price
            if not better:
                continue
            seq[-1] = pv
        else:
            seq.append(pv)
        if len(seq) > keep:
            del seq[0]
        yield tuple(seq)


# --------------------------------------------------------------------------- methods


def _fractal(bars: pd.DataFrame, depth: int) -> list[Pivot]:
    high = bars["high"].to_numpy(dtype=float)
    low = bars["low"].to_numpy(dtype=float)
    idx = pd.DatetimeIndex(bars.index)
    n = len(bars)
    out: list[Pivot] = []
    for i in range(depth, n - depth):
        c = i + depth
        left_h, right_h = high[i - depth : i], high[i + 1 : c + 1]
        if high[i] > left_h.max() and high[i] >= right_h.max():  # ties: the first bar
            out.append(Pivot(i, idx[i], float(high[i]), "high", c, idx[c]))
        left_l, right_l = low[i - depth : i], low[i + 1 : c + 1]
        if low[i] < left_l.min() and low[i] <= right_l.min():
            out.append(Pivot(i, idx[i], float(low[i]), "low", c, idx[c]))
    return out


def _zigzag(bars: pd.DataFrame, p: PivotParams) -> list[Pivot]:
    high = bars["high"].to_numpy(dtype=float)
    low = bars["low"].to_numpy(dtype=float)
    idx = pd.DatetimeIndex(bars.index)
    n = len(bars)
    atr = true_range_atr(bars, p.atr_length) if p.threshold_atr is not None else None

    def thr(j: int, price: float) -> float:
        if atr is not None:
            assert p.threshold_atr is not None
            return float(p.threshold_atr * atr[j]) if np.isfinite(atr[j]) else np.inf
        return price * p.threshold_pct / 100.0

    out: list[Pivot] = []

    def lock(i: int, kind: PivotKind, j: int) -> None:
        c = min(max(j, i + p.depth), n - 1)
        if max(j, i + p.depth) > n - 1:
            return  # not confirmed within the data
        price = high[i] if kind == "high" else low[i]
        out.append(Pivot(i, idx[i], float(price), kind, c, idx[c]))

    trend = 0  # +1 tracking a high, -1 tracking a low, 0 undecided
    hi_i = lo_i = 0
    ext = 0
    for j in range(n):
        if trend == 0:
            if high[j] > high[hi_i]:
                hi_i = j
            if low[j] < low[lo_i]:
                lo_i = j
            if lo_i < j and high[j] - low[lo_i] >= thr(j, low[lo_i]):
                lock(lo_i, "low", j)
                trend, ext = 1, j
            elif hi_i < j and high[hi_i] - low[j] >= thr(j, high[hi_i]):
                lock(hi_i, "high", j)
                trend, ext = -1, j
        elif trend == 1:
            if high[j] > high[ext]:
                ext = j
            elif high[ext] - low[j] >= thr(j, high[ext]):
                lock(ext, "high", j)
                trend, ext = -1, j
        elif low[j] < low[ext]:
            ext = j
        elif high[j] - low[ext] >= thr(j, low[ext]):
            lock(ext, "low", j)
            trend, ext = 1, j
    out.sort(key=lambda x: (x.confirmed_index, x.index))
    return out


__all__ = [
    "Pivot",
    "PivotKind",
    "PivotParams",
    "confirmed_by",
    "find_pivots",
    "iter_snapshots",
    "true_range_atr",
]
