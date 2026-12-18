"""RSI divergence: price and RSI disagree at two consecutive swing points.

Works on any instrument and timeframe: high/low/close and RSI, no volume.

Swing points (fractal pivots, causal)
-------------------------------------

Bar ``i`` is a swing low when ``low[i]`` is below every low of the ``pivot_left`` bars before it
and not above any low of the ``pivot_right`` bars after it (swing highs likewise on ``high``).
A pivot is only **known at the close of bar ``i + pivot_right``** (its *confirmation bar*);
every output below is stamped on that bar, never on the pivot bar itself.

Divergence (compared with the previous swing of the same kind)
--------------------------------------------------------------

Two consecutive swing lows ``p1`` -> ``p2`` (or highs), ``min_gap <= i2 - i1 <= max_gap`` bars
apart, with RSI read at the pivot bars themselves:

==================  =====================  =====================  ============================
column              price                  RSI                    extra condition
==================  =====================  =====================  ============================
``bull``            lower low              higher low (+diff)     ``rsi[p1] <= os_level``
``hidden_bull``     higher low             lower low (-diff)
``bear``            higher high            lower high (-diff)     ``rsi[p1] >= ob_level``
``hidden_bear``     lower high             higher high (+diff)
==================  =====================  =====================  ============================

``diff`` is ``min_rsi_diff`` RSI points. ``os_level = 100`` / ``ob_level = 0`` switch the
extreme-zone filters off.

Output columns (float, aligned to ``bars``)
-------------------------------------------

==================================  ==========================================================
``bull`` ``hidden_bull``            1 on the bar the divergence is confirmed, else 0
``bear`` ``hidden_bear``
``bull_age`` ... ``hidden_bear_age``  bars since the latest such confirmation (0 on it), NaN
                                    before the first one
``bull_low`` ``hidden_bull_low``    the second swing low of the latest bullish divergence
``bear_high`` ``hidden_bear_high``  the second swing high of the latest bearish divergence
==================================  ==========================================================

Everything at bar ``t`` uses bars ``<= t`` only; a strategy may act on it at the next open.
The first ``warmup_bars`` rows are NaN. The only Python loop is over pivots (sparse).
"""

from __future__ import annotations

from itertools import pairwise
from typing import Self

import numpy as np
import pandas as pd
from pydantic import Field, model_validator

from backtestlab.core.interfaces import Indicator, Params
from backtestlab.core.registry import register_indicator
from backtestlab.indicators.rsi import RSI, RsiParams


class RsiDivParams(Params):
    rsi_len: int = Field(default=14, ge=2, le=100, description="RSI length")
    pivot_left: int = Field(default=5, ge=1, le=50, description="Bars before a swing point")
    pivot_right: int = Field(
        default=3, ge=1, le=50, description="Bars after a swing point (= confirmation delay)"
    )
    min_gap: int = Field(default=5, ge=1, le=500, description="Min bars between the two swings")
    max_gap: int = Field(default=60, ge=2, le=500, description="Max bars between the two swings")
    min_rsi_diff: float = Field(
        default=2.0, ge=0, le=50, description="Min RSI disagreement in points"
    )
    os_level: float = Field(
        default=40.0, ge=0, le=100, description="Regular bull: first RSI low at or below (100=off)"
    )
    ob_level: float = Field(
        default=60.0, ge=0, le=100, description="Regular bear: first RSI high at or above (0=off)"
    )

    @model_validator(mode="after")
    def _gaps(self) -> Self:
        if self.min_gap > self.max_gap:
            raise ValueError("min_gap must not exceed max_gap")
        return self


_KINDS = ("bull", "hidden_bull", "bear", "hidden_bear")


@register_indicator("rsi_div")
class RsiDivergence(Indicator[RsiDivParams]):
    """Regular and hidden RSI divergences between consecutive fractal swing points."""

    params_model = RsiDivParams
    version = "1.0.0"

    @property
    def warmup_bars(self) -> int:
        p = self.params
        return p.rsi_len + p.pivot_left + p.pivot_right

    def compute(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        n = len(bars)
        high = bars["high"].to_numpy(dtype=float)
        low = bars["low"].to_numpy(dtype=float)
        rsi = RSI(RsiParams(length=p.rsi_len)).compute(bars).to_numpy(dtype=float)

        flags = {k: np.zeros(n) for k in _KINDS}
        level = {k: np.full(n, np.nan) for k in _KINDS}

        for i1, i2 in _pairs(_swing_lows(low, p.pivot_left, p.pivot_right), p):
            r1, r2 = rsi[i1], rsi[i2]
            if not (np.isfinite(r1) and np.isfinite(r2)):
                continue
            c = i2 + p.pivot_right
            if low[i2] < low[i1] and r2 >= r1 + p.min_rsi_diff and r1 <= p.os_level:
                flags["bull"][c], level["bull"][c] = 1.0, low[i2]
            elif low[i2] > low[i1] and r2 <= r1 - p.min_rsi_diff:
                flags["hidden_bull"][c], level["hidden_bull"][c] = 1.0, low[i2]

        for i1, i2 in _pairs(_swing_highs(high, p.pivot_left, p.pivot_right), p):
            r1, r2 = rsi[i1], rsi[i2]
            if not (np.isfinite(r1) and np.isfinite(r2)):
                continue
            c = i2 + p.pivot_right
            if high[i2] > high[i1] and r2 <= r1 - p.min_rsi_diff and r1 >= p.ob_level:
                flags["bear"][c], level["bear"][c] = 1.0, high[i2]
            elif high[i2] < high[i1] and r2 >= r1 + p.min_rsi_diff:
                flags["hidden_bear"][c], level["hidden_bear"][c] = 1.0, high[i2]

        pos = np.arange(n, dtype=float)
        cols: dict[str, np.ndarray] = {}
        for k in _KINDS:
            cols[k] = flags[k]
        for k in _KINDS:
            last = pd.Series(np.where(flags[k] > 0, pos, np.nan)).ffill().to_numpy()
            cols[f"{k}_age"] = pos - last
        for k, name in (
            ("bull", "bull_low"),
            ("hidden_bull", "hidden_bull_low"),
            ("bear", "bear_high"),
            ("hidden_bear", "hidden_bear_high"),
        ):
            cols[name] = pd.Series(level[k]).ffill().to_numpy()

        frame = pd.DataFrame(cols, index=bars.index)
        frame.iloc[: self.warmup_bars] = np.nan
        return frame


def _swing_lows(low: np.ndarray, left: int, right: int) -> np.ndarray:
    """Pivot-low bar positions (strictly below the left window, not above the right one)."""
    n = len(low)
    s = pd.Series(low)
    left_min = s.shift(1).rolling(left, min_periods=left).min().to_numpy()
    # min of low[i+1 .. i+right]; only read for pivots, whose confirmation bar i+right < n
    right_min = s[::-1].shift(1).rolling(right, min_periods=right).min()[::-1].to_numpy()
    with np.errstate(invalid="ignore"):
        ok = (low < left_min) & (low <= right_min)
    ok[max(n - right, 0) :] = False
    return np.flatnonzero(ok)


def _swing_highs(high: np.ndarray, left: int, right: int) -> np.ndarray:
    return _swing_lows(-high, left, right)


def _pairs(pivots: np.ndarray, p: RsiDivParams) -> list[tuple[int, int]]:
    """Consecutive pivots within the allowed gap (each compared with the one just before)."""
    out = []
    for a, b in pairwise(pivots):
        if p.min_gap <= b - a <= p.max_gap:
            out.append((int(a), int(b)))
    return out
