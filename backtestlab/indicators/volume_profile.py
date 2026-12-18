"""Volume Profile: at which prices the volume of a day / week / month traded.

Kite gives OHLCV bars, not trades at each price, so the profile is built from bars the way
TradingView builds it from lower-timeframe bars:

* The period's range ``[low, high]`` is cut into ``rows`` equal price rows.
* Each bar's volume is spread **uniformly over its own high-low range** and added to the rows
  that range overlaps, in proportion to the overlap. A bar with ``high == low`` puts all its
  volume in the row holding that price. The finer the bars (5min rather than 1D), the closer
  this is to the real traded-at-price volume.
* **POC** (point of control) is the middle of the row with the most volume (the lowest such
  row on a tie).
* **Value Area** starts at the POC row and repeatedly adds the neighbouring row (the next one
  above or the next one below) holding more volume, the one above on a tie, until it holds
  ``value_area_pct`` % of the period's volume. **VAH / VAL** are the top edge of its highest
  row and the bottom edge of its lowest row.

The indicator (``volume_profile``)
----------------------------------

On every bar it outputs ``poc``, ``vah`` and ``val`` of the **previous completed** period,
computed from the bars it is given. A period is only complete once the next one has started,
so the values change on the first bar of a period and never use the current period's bars
(no lookahead). The first period in the input may have been cut short (the data starts
mid-month), so it is never used: the first **two** periods are NaN, and values do not depend on
where the input starts within a period. After a gap in the data with no bars for a whole
period, "previous" is the last period that has bars. A bar belongs to the day / week
(Mon-Sun) / month / quarter / year containing its START, in Asia/Kolkata time.

``period="auto"`` uses ``day`` on intraday bars, ``month`` on 1D, ``quarter`` on 1W and
``year`` on 1M. A period no longer than one bar (``day`` on 1D bars) is rejected: each bar
would be its own profile. For an accurate daily profile, give it intraday bars;
``services/volume_profile.py`` (the Volume Profile page) picks the finest stored bars for each
period itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.interfaces import Indicator, Params
from backtestlab.core.market import IST_NAME
from backtestlab.core.registry import register_indicator
from backtestlab.indicators.vwap import bar_kind

Period = Literal["auto", "day", "week", "month", "quarter", "year"]

AUTO_PERIOD: dict[str, Period] = {"intraday": "day", "1D": "month", "1W": "quarter", "1M": "year"}
# Length rank of periods and bar sizes, for rejecting a period that holds only one bar.
_RANK = {"intraday": -1, "day": 0, "1D": 0, "week": 1, "1W": 1, "month": 2, "1M": 2,
         "quarter": 3, "year": 4}  # fmt: skip
PANDAS_PERIOD = {"day": "D", "week": "W-SUN", "month": "M", "quarter": "Q-DEC", "year": "Y-DEC"}


@dataclass(frozen=True, slots=True)
class Profile:
    """One period's profile: ``edges`` has ``len(volume) + 1`` ascending price edges."""

    edges: np.ndarray
    volume: np.ndarray
    poc: float
    vah: float
    val: float
    poc_row: int
    va_lo_row: int
    va_hi_row: int


def histogram(
    high: np.ndarray, low: np.ndarray, volume: np.ndarray, edges: np.ndarray
) -> np.ndarray:
    """Volume per price row, each bar's volume spread uniformly over its own high-low range."""
    lo_e, hi_e = edges[:-1][None, :], edges[1:][None, :]
    h, lo, v = high[:, None], low[:, None], volume[:, None]
    span = h - lo
    overlap = np.clip(np.minimum(h, hi_e) - np.maximum(lo, lo_e), 0.0, None)
    with np.errstate(divide="ignore", invalid="ignore"):
        share = np.where(span > 0, overlap / span, 0.0)
    flat = span[:, 0] <= 0
    if flat.any():  # a bar with no range: all of it in the row holding its price
        rows = np.clip(np.searchsorted(edges, low[flat], side="right") - 1, 0, len(edges) - 2)
        share[flat] = 0.0
        share[np.flatnonzero(flat), rows] = 1.0
    out: np.ndarray = (share * v).sum(axis=0)
    return out


def value_area(volume: np.ndarray, pct: float) -> tuple[int, int, int]:
    """``(poc_row, lowest_row, highest_row)`` of the value area holding ``pct`` % of volume."""
    poc = int(np.argmax(volume))
    target = volume.sum() * pct / 100.0
    lo = hi = poc
    acc = volume[poc]
    while acc < target and (lo > 0 or hi < len(volume) - 1):
        above = volume[hi + 1] if hi < len(volume) - 1 else -1.0
        below = volume[lo - 1] if lo > 0 else -1.0
        if above >= below:
            hi += 1
            acc += above
        else:
            lo -= 1
            acc += below
    return poc, lo, hi


def build_profile(bars: pd.DataFrame, rows: int, value_area_pct: float) -> Profile | None:
    """The profile of all ``bars`` (one period); ``None`` when no volume traded."""
    high = bars["high"].to_numpy(dtype=float)
    low = bars["low"].to_numpy(dtype=float)
    vol = np.nan_to_num(bars["volume"].to_numpy(dtype=float), nan=0.0)
    if len(bars) == 0 or vol.sum() <= 0:
        return None
    top, bottom = float(np.nanmax(high)), float(np.nanmin(low))
    if top <= bottom:  # the whole period traded at one price
        edges = np.array([bottom, bottom])
        hist = np.array([vol.sum()])
    else:
        edges = np.linspace(bottom, top, rows + 1)
        hist = histogram(high, low, vol, edges)
    poc, lo, hi = value_area(hist, value_area_pct)
    return Profile(
        edges=edges,
        volume=hist,
        poc=float((edges[poc] + edges[poc + 1]) / 2),
        vah=float(edges[hi + 1]),
        val=float(edges[lo]),
        poc_row=poc,
        va_lo_row=lo,
        va_hi_row=hi,
    )


def period_keys(index: pd.Index, period: str) -> pd.PeriodIndex:
    """The IST day / week / month / quarter / year each timestamp starts in."""
    local = pd.DatetimeIndex(index).tz_convert(IST_NAME).tz_localize(None)
    return local.to_period(PANDAS_PERIOD[period])


class VolumeProfileParams(Params):
    period: Period = Field(default="auto", description="Profile period; auto picks per timeframe")
    rows: int = Field(default=24, ge=2, le=500, description="Number of price rows")
    value_area_pct: float = Field(
        default=70.0, gt=0, le=100, description="Share of volume in the value area, %"
    )


@register_indicator("volume_profile")
class VolumeProfile(Indicator[VolumeProfileParams]):
    """Previous period's volume profile POC / VAH / VAL (day, week, month...) on every bar."""

    params_model = VolumeProfileParams
    version = "1"  # bump when the output changes

    def resolve_period(self, bars: pd.DataFrame) -> str:
        kind = bar_kind(bars)
        period = self.params.period
        if period == "auto":
            return AUTO_PERIOD[kind]
        if _RANK[period] <= _RANK[kind]:
            raise ValueError(
                f"volume profile period {period!r} holds one {kind} bar, so each bar would be "
                f"its own profile; use a longer period (auto uses {AUTO_PERIOD[kind]!r})"
            )
        return period

    def compute(self, bars: pd.DataFrame) -> pd.DataFrame:
        period = self.resolve_period(bars)
        keys = period_keys(bars.index, period)
        out = pd.DataFrame(np.nan, index=bars.index, columns=["poc", "vah", "val"])
        if bars.empty:
            return out
        codes = np.asarray(keys.asi8)
        prev: Profile | None = None
        for n, code in enumerate(np.unique(codes)):  # ascending: periods in time order
            idx = np.flatnonzero(codes == code)
            if prev is not None:
                out.iloc[idx] = (prev.poc, prev.vah, prev.val)
            if n == 0:
                continue  # the input may start mid-period: never use a partial first profile
            prev = build_profile(bars.iloc[idx], self.params.rows, self.params.value_area_pct)
        return out
