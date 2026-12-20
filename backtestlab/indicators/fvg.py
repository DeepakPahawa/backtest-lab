"""Fair Value Gap (FVG, a.k.a. imbalance): a price range the market skipped in three candles.

Works on any instrument and timeframe: open/high/low/close arithmetic and ATR, no volume.

Detection (candles ``t-2``, ``t-1``, ``t``; known only when bar ``t`` has closed)
-------------------------------------------------------------------------------

* **Bullish FVG**: ``low[t] > high[t-2]``. The zone is ``bottom = high[t-2]`` ..
  ``top = low[t]``; the middle candle's body ran through it without being traded in by the
  outer candles.
* **Bearish FVG**: ``high[t] < low[t-2]``. The zone is ``bottom = high[t]`` ..
  ``top = low[t-2]``.
* **Size filter** (optional): the zone height ``top - bottom`` must be at least
  ``min_size_atr * ATR(atr_length)[t]``. ``0`` keeps every gap (the textbook rule).

Quality filters (optional, all off by default, so the default output is the textbook gap)
---------------------------------------------------------------------------------------

* **Displacement**: the middle candle ``t-1`` is a real impulse in the gap's direction (bull:
  ``close > open``), its body ``|close - open|`` at least ``displacement_atr * ATR[t-2]`` (the
  ATR *before* the impulse).
* **Body share**: that body is at least ``min_body_pct`` (0..1) of the middle candle's range,
  so a long-wick candle does not count as displacement.
* **Break of structure**: with ``bos_lookback = L > 0``, candle ``t`` closes above the highest
  high of the ``L`` bars ending at candle ``t-2`` (bear: below their lowest low), i.e. the
  impulse broke the recent range.

* **All green** (``green_candles``): all three candles ``t-2``, ``t-1`` and ``t`` of a bullish gap
  closed above their open (a bearish gap: all three closed below it). A gap with any candle of the
  other colour is not a gap at all: it never signals and is never tracked.

Life cycle of a gap (decided from bar ``t+1`` on, using each bar's own high/low)
--------------------------------------------------------------------------------

A gap is *active* from the bar it forms until it is mitigated, i.e. price trades back into it:

* ``mitigation="touch"``: first bar whose low (bull) / high (bear) reaches the near edge
  (``low <= top`` / ``high >= bottom``).
* ``mitigation="half"``: reaches the 50% level (consequent encroachment).
* ``mitigation="full"``: trades through the far edge (``low <= bottom`` / ``high >= top``).

The mitigating bar is already *not* active (its own data is closed when the output is read).
``max_age > 0`` also retires a gap after that many bars; ``0`` means never.

A gap is *fresh* up to and including the first bar after it formed that touches its near edge
(the first retest); from the bar after that it is no longer fresh.

Output columns (float, aligned to ``bars``; NaN for the first ``warmup_bars`` rows)
------------------------------------------------------------------------------------

==============================  ==========================================================
``fvg``                         ``+1`` bullish / ``-1`` bearish gap formed on this bar, else 0
``fvg_top``, ``fvg_bottom``     bounds of the gap formed on this bar, else NaN
``bull_top``, ``bull_bottom``   bounds of the most recent still-active bullish gap (support)
``bull_mid``                    its 50% level (consequent encroachment)
``bull_born``, ``bear_born``    position (0-based row) of the bar that completed that gap, so its
                                candles are rows ``born-2``, ``born-1``, ``born``; else NaN
``bull_fresh``                  1 while that gap has not been retested before this bar, else 0
``bear_top``, ``bear_bottom``   bounds of the most recent still-active bearish gap (resistance)
``bear_mid``, ``bear_fresh``    the same for the bearish gap
``bull_count``, ``bear_count``  number of active gaps of each side
==============================  ==========================================================

Everything at bar ``t`` uses bars ``<= t`` only, so a strategy may act on it at the *next*
bar's open. The only Python loop is over gaps (sparse), never over bars.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.interfaces import Indicator, Params
from backtestlab.core.registry import register_indicator
from backtestlab.indicators.atr import ATR, AtrParams

Mitigation = Literal["touch", "half", "full"]
_DEPTH: dict[str, float] = {"touch": 0.0, "half": 0.5, "full": 1.0}


class FvgParams(Params):
    min_size_atr: float = Field(
        default=0.0, ge=0, le=10, description="Min gap height in ATRs (0 keeps every gap)"
    )
    atr_length: int = Field(default=14, ge=1, description="ATR length for the size filters")
    mitigation: Mitigation = Field(
        default="touch", description="touch = price enters, half = 50% filled, full = fully filled"
    )
    max_age: int = Field(default=0, ge=0, description="Retire a gap after N bars (0 = never)")
    displacement_atr: float = Field(
        default=0.0, ge=0, le=10, description="Min middle-candle body in ATRs (0 = off)"
    )
    min_body_pct: float = Field(
        default=0.0, ge=0, le=1, description="Min middle-candle body as a share of its range"
    )
    bos_lookback: int = Field(
        default=0, ge=0, le=500, description="Candle 3 must close beyond the N-bar range (0 = off)"
    )
    green_candles: bool = Field(
        default=False,
        description="All three candles must be the gap's colour (bull: green, bear: red)",
    )


@register_indicator("fvg")
class FairValueGap(Indicator[FvgParams]):
    """3-candle Fair Value Gap with quality filters, mitigation and first-retest tracking."""

    params_model = FvgParams
    version = "1.3.0"

    def compute(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        n = len(bars)
        high = bars["high"].to_numpy(dtype=float)
        low = bars["low"].to_numpy(dtype=float)
        nan = np.full(n, np.nan)
        bull, bear, bull_top, bull_bottom, bear_top, bear_bottom = self._candidates(bars)

        depth = _DEPTH[p.mitigation]
        cols = ("top", "bottom", "mid", "fresh", "born")
        out = {f"{side}_{c}": nan.copy() for side in ("bull", "bear") for c in cols}
        bull_n, bear_n = np.zeros(n + 1), np.zeros(n + 1)  # difference arrays for the counts
        # Bullish: mitigated when a low reaches `level`; bearish: when a high does.
        for t in map(int, np.flatnonzero(bull)):
            top, bottom = bull_top[t], bull_bottom[t]
            end = self._end(t, n, low <= top - depth * (top - bottom))
            first = self._first(t, end, low <= top)
            self._fill(out, "bull", t, end, first, top, bottom)
            bull_n[t] += 1
            bull_n[end] -= 1
        for t in map(int, np.flatnonzero(bear)):
            top, bottom = bear_top[t], bear_bottom[t]
            end = self._end(t, n, high >= bottom + depth * (top - bottom))
            first = self._first(t, end, high >= bottom)
            self._fill(out, "bear", t, end, first, top, bottom)
            bear_n[t] += 1
            bear_n[end] -= 1

        frame = pd.DataFrame(
            {
                "fvg": bull.astype(float) - bear.astype(float),
                "fvg_top": np.where(bull, bull_top, np.where(bear, bear_top, np.nan)),
                "fvg_bottom": np.where(bull, bull_bottom, np.where(bear, bear_bottom, np.nan)),
                "bull_top": out["bull_top"],
                "bull_bottom": out["bull_bottom"],
                "bear_top": out["bear_top"],
                "bear_bottom": out["bear_bottom"],
                "bull_count": np.cumsum(bull_n)[:n],
                "bear_count": np.cumsum(bear_n)[:n],
                "bull_mid": out["bull_mid"],
                "bull_fresh": out["bull_fresh"],
                "bear_mid": out["bear_mid"],
                "bear_fresh": out["bear_fresh"],
                "bull_born": out["bull_born"],
                "bear_born": out["bear_born"],
            },
            index=bars.index,
        )
        frame.iloc[: self.warmup_bars] = np.nan
        return frame

    def _candidates(
        self, bars: pd.DataFrame
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Gap flags and bounds per formation bar ``t`` after the size / quality filters."""
        p = self.params
        n = len(bars)
        op = bars["open"].to_numpy(dtype=float)
        high = bars["high"].to_numpy(dtype=float)
        low = bars["low"].to_numpy(dtype=float)
        close = bars["close"].to_numpy(dtype=float)
        nan = np.full(n, np.nan)
        bull_top, bull_bottom = nan.copy(), nan.copy()
        bear_top, bear_bottom = nan.copy(), nan.copy()
        if n > 2:
            bull_top[2:], bull_bottom[2:] = low[2:], high[:-2]
            bear_top[2:], bear_bottom[2:] = low[:-2], high[2:]
        atr = nan
        if p.min_size_atr > 0 or p.displacement_atr > 0:
            atr = ATR(AtrParams(length=p.atr_length)).compute(bars).to_numpy(dtype=float)
        with np.errstate(invalid="ignore"):  # NaN compares False: never a gap
            bull = bull_top > bull_bottom
            bear = bear_top > bear_bottom
            if p.min_size_atr > 0:
                floor = p.min_size_atr * atr
                bull &= (bull_top - bull_bottom) >= floor
                bear &= (bear_top - bear_bottom) >= floor
            if n > 2 and (p.displacement_atr > 0 or p.min_body_pct > 0):
                body, rng, atr_before = nan.copy(), nan.copy(), nan.copy()  # middle candle, at t
                body[2:] = close[1:-1] - op[1:-1]
                rng[2:] = high[1:-1] - low[1:-1]
                atr_before[2:] = atr[:-2]
                size = np.abs(body)
                ok = np.ones(n, bool)
                if p.displacement_atr > 0:
                    ok &= size >= p.displacement_atr * atr_before
                if p.min_body_pct > 0:
                    ok &= size >= p.min_body_pct * rng
                bull &= ok & (body > 0)
                bear &= ok & (body < 0)
            if n > 2 and p.green_candles:
                bull_ok, bear_ok = self._colour_ok(op, close)
                bull &= bull_ok
                bear &= bear_ok
            if n > 2 and p.bos_lookback > 0:
                look = p.bos_lookback
                hh = bars["high"].rolling(look, min_periods=look).max().to_numpy(dtype=float)
                ll = bars["low"].rolling(look, min_periods=look).min().to_numpy(dtype=float)
                prior_hh, prior_ll = nan.copy(), nan.copy()  # range ending at candle t-2
                prior_hh[2:], prior_ll[2:] = hh[:-2], ll[:-2]
                bull &= close > prior_hh
                bear &= close < prior_ll
        return bull, bear, bull_top, bull_bottom, bear_top, bear_bottom

    @staticmethod
    def _colour_ok(op: np.ndarray, close: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Per formation bar ``t``: candles ``t-2``, ``t-1``, ``t`` all green (bull) / all red
        (bear). A doji (close == open) is neither colour."""
        up, down = close > op, close < op
        n = len(op)
        bull_ok, bear_ok = np.zeros(n, bool), np.zeros(n, bool)
        bull_ok[2:] = up[2:] & up[1:-1] & up[:-2]
        bear_ok[2:] = down[2:] & down[1:-1] & down[:-2]
        return bull_ok, bear_ok

    @staticmethod
    def _fill(  # noqa: PLR0917
        out: dict[str, np.ndarray],
        side: str,
        t: int,
        end: int,
        first: int,
        top: float,
        bottom: float,
    ) -> None:
        """Write gap ``t`` over its active span ``[t, end)`` (a later gap overwrites it)."""
        out[f"{side}_top"][t:end] = top
        out[f"{side}_bottom"][t:end] = bottom
        out[f"{side}_mid"][t:end] = (top + bottom) / 2
        out[f"{side}_born"][t:end] = t
        fresh = np.zeros(end - t)
        fresh[: max(0, min(first, end) + 1 - t)] = 1.0
        out[f"{side}_fresh"][t:end] = fresh

    def _end(self, t: int, n: int, hit: np.ndarray) -> int:
        """First bar (exclusive end of the active span) where gap ``t`` is mitigated or aged out."""
        stop = n if self.params.max_age == 0 else min(n, t + self.params.max_age + 1)
        seg = hit[t + 1 : stop]
        k = int(seg.argmax()) if seg.size else 0
        return t + 1 + k if seg.size and seg[k] else stop

    @staticmethod
    def _first(t: int, end: int, touch: np.ndarray) -> int:
        """First bar after ``t`` (within the active span) touching the near edge, else ``end``.

        With touch mitigation that bar is the mitigating one (``end`` itself), so it is looked
        for up to and including ``end``."""
        seg = touch[t + 1 : end + 1]
        k = int(seg.argmax()) if seg.size else 0
        return t + 1 + k if seg.size and seg[k] else end

    @property
    def warmup_bars(self) -> int:
        p = self.params
        uses_atr = p.min_size_atr > 0 or p.displacement_atr > 0
        return max(2, p.atr_length if uses_atr else 0, p.bos_lookback + 2 if p.bos_lookback else 0)
