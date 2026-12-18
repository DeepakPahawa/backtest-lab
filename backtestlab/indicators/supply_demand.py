"""Supply & Demand zones (base-and-impulse): where big players left unfilled orders.

Works on any instrument and timeframe; high/low/close/open arithmetic and ATR only.

Detection (known only when the impulse bar ``t`` has closed)
------------------------------------------------------------

* **Base**: 1..``max_base`` consecutive quiet candles ending at ``t-1``, each with a range of at
  most ``base_atr * ATR[t-1]`` (price pausing: orders being accumulated).
* **Demand zone** (buy area): bar ``t`` is a strong up candle, ``close - open >=
  impulse_atr * ATR[t-1]``, and closes above the base high, i.e. price left the base upward.
  Zone = ``bottom`` (base low, the *distal* edge) .. ``top`` (base high, the *proximal* edge).
* **Supply zone** (sell area): the mirror image, a strong down candle closing below the base low.

Life cycle (decided from bar ``t+1`` on)
----------------------------------------

A zone is *active* from the bar that confirms it until it is broken: ``invalidation="close"``
retires a demand zone on the first close below ``bottom`` (supply: above ``top``); ``"wick"``
already does so when the low (high) pierces it. ``max_age > 0`` also retires it after that many
bars. The breaking bar is itself *not* active. A **retest** is an active bar that trades back
into the zone (demand: ``low <= top``; supply: ``high >= bottom``).

Output columns (float, aligned to ``bars``; NaN for the first ``warmup_bars`` rows)
------------------------------------------------------------------------------------

==============================  ==========================================================
``zone``                        ``+1`` demand / ``-1`` supply zone confirmed on this bar, else 0
``zone_top``, ``zone_bottom``   bounds of the zone confirmed on this bar, else NaN
``demand_top``, ``demand_bottom``  most recent still-active demand zone (where to buy)
``supply_top``, ``supply_bottom``  most recent still-active supply zone (where to sell)
``demand_count``, ``supply_count`` number of active zones of each side
``signal``                      ``+1`` bar retests an active demand zone (buy area), ``-1`` bar
                                retests an active supply zone (sell area), else 0. With
                                ``fresh_only`` only the first retest of each zone counts.
==============================  ==========================================================

Everything at bar ``t`` uses bars ``<= t`` only, so a strategy may act on it at the *next*
bar's open. The only Python loops are over zones (sparse) and ``max_base``, never over bars.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.interfaces import Indicator, Params, param
from backtestlab.core.registry import register_indicator
from backtestlab.indicators.atr import ATR, AtrParams

Invalidation = Literal["close", "wick"]


class SupplyDemandParams(Params):
    atr_length: int = Field(default=14, ge=1, description="ATR length used for all size tests")
    impulse_atr: float = param(
        1.5, ge=0.1, le=10, step=0.1, description="Min impulse candle body in ATRs"
    )
    base_atr: float = param(
        0.8, ge=0.1, le=5, step=0.1, description="Max range of a base candle in ATRs"
    )
    max_base: int = Field(default=3, ge=1, le=10, description="Max candles in the base")
    invalidation: Invalidation = Field(
        default="close", description="close = a close beyond the zone breaks it, wick = any touch"
    )
    fresh_only: bool = Field(default=True, description="Signal only on a zone's first retest")
    max_age: int = Field(default=0, ge=0, description="Retire a zone after N bars (0 = never)")


@register_indicator("supply_demand")
class SupplyDemand(Indicator[SupplyDemandParams]):
    """Base-and-impulse supply/demand zones with retest signals and nearest-active-zone levels."""

    params_model = SupplyDemandParams
    version = "1.0.0"

    def compute(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        n = len(bars)
        o, h, lo, c = (bars[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
        atr = ATR(AtrParams(length=p.atr_length)).compute(bars).to_numpy(dtype=float)
        prev_atr = np.r_[np.nan, atr[:-1]]  # ATR as known before bar t

        with np.errstate(invalid="ignore"):  # NaN compares False: never a base / impulse
            base_ok = (h - lo) <= p.base_atr * atr
            body = c - o
            strong_up = body >= p.impulse_atr * prev_atr
            strong_dn = -body >= p.impulse_atr * prev_atr

        # Longest run (<= max_base) of base candles ending at t-1, and its high / low.
        run = np.zeros(n, dtype=int)
        alive = np.ones(n, dtype=bool)
        base_hi = np.full(n, np.nan)
        base_lo = np.full(n, np.nan)
        for j in range(1, min(p.max_base, n - 1) + 1):
            alive[:j] = False
            alive[j:] &= base_ok[: n - j]
            run += alive
            hi_j, lo_j = np.full(n, np.nan), np.full(n, np.nan)
            hi_j[j:] = pd.Series(h).rolling(j).max().to_numpy()[j - 1 : n - 1]
            lo_j[j:] = pd.Series(lo).rolling(j).min().to_numpy()[j - 1 : n - 1]
            pick = run == j
            base_hi[pick], base_lo[pick] = hi_j[pick], lo_j[pick]

        with np.errstate(invalid="ignore"):
            demand = (run > 0) & strong_up & (c > base_hi)
            supply = (run > 0) & strong_dn & (c < base_lo)

        nan = np.full(n, np.nan)
        out = {
            k: nan.copy() for k in ("demand_top", "demand_bottom", "supply_top", "supply_bottom")
        }
        count = {"demand": np.zeros(n + 1), "supply": np.zeros(n + 1)}
        signal = np.zeros(n)
        wick = p.invalidation == "wick"

        for t in np.flatnonzero(demand)[::-1]:  # newest first: it owns the slot while active
            top, bot = base_hi[t], base_lo[t]
            end = self._end(t, n, (lo if wick else c) < bot)
            self._paint(out, "demand", slice(t, end), (top, bot))
            count["demand"][t] += 1
            count["demand"][end] -= 1
            touch = np.flatnonzero(lo[t + 1 : end] <= top) + t + 1
            signal[touch[:1] if p.fresh_only else touch] += 1
        for t in np.flatnonzero(supply)[::-1]:
            top, bot = base_hi[t], base_lo[t]
            end = self._end(t, n, (h if wick else c) > top)
            self._paint(out, "supply", slice(t, end), (top, bot))
            count["supply"][t] += 1
            count["supply"][end] -= 1
            touch = np.flatnonzero(h[t + 1 : end] >= bot) + t + 1
            signal[touch[:1] if p.fresh_only else touch] -= 1

        frame = pd.DataFrame(
            {
                "zone": demand.astype(float) - supply.astype(float),
                "zone_top": np.where(demand | supply, base_hi, np.nan),
                "zone_bottom": np.where(demand | supply, base_lo, np.nan),
                **out,
                "demand_count": np.cumsum(count["demand"])[:n],
                "supply_count": np.cumsum(count["supply"])[:n],
                "signal": np.clip(signal, -1, 1),
            },
            index=bars.index,
        )
        frame.iloc[: self.warmup_bars] = np.nan
        return frame

    @staticmethod
    def _paint(
        out: dict[str, np.ndarray], side: str, span: slice, bounds: tuple[float, float]
    ) -> None:
        """Write (top, bottom) over ``span`` where no newer zone has already claimed the slot."""
        free = np.isnan(out[f"{side}_top"][span])
        out[f"{side}_top"][span][free] = bounds[0]
        out[f"{side}_bottom"][span][free] = bounds[1]

    def _end(self, t: int, n: int, broken: np.ndarray) -> int:
        """First bar (exclusive end of the active span) where the zone breaks or ages out."""
        stop = n if self.params.max_age == 0 else min(n, t + self.params.max_age + 1)
        seg = broken[t + 1 : stop]
        return t + 1 + int(seg.argmax()) if seg.size and seg.any() else stop

    @property
    def warmup_bars(self) -> int:
        return self.params.atr_length + 1
