"""Volume-weighted average price: session VWAP intraday, anchored VWAP on daily and above.

``VWAP = cumsum(price * volume) / cumsum(volume)``, restarted at every anchor. ``price`` is
the source (default ``hlc3``, the typical price).

Which anchor applies
--------------------

==========  ====================  =============================================
Timeframe   ``anchor="auto"``     Allowed anchors
==========  ====================  =============================================
1H, 4H      session               session, week, month, quarter, year, custom_date
1D          month                 week, month, quarter, year, custom_date
1W          quarter               month, quarter, year, custom_date
1M          year                  quarter, year, custom_date
==========  ====================  =============================================

* **session** resets on the first bar of each trading day. 4H bars are built from Kite's
  60minute bars and both carry their real session volume, so the session VWAP of 4H bars is
  the 60minute session VWAP sampled at 4H granularity (with the 4H bar's own typical price).
* On 1D/1W/1M bars a session VWAP is meaningless (each bar would be its own session and the
  VWAP would just equal the typical price), so those timeframes use an ANCHORED VWAP. Any
  anchor no longer than one bar (session on 1D, week on 1W, month on 1M) is rejected.
* A bar belongs to the week (Mon-Sun) / month / quarter / year that contains its START.
* **custom_date** accumulates from the first bar starting on or after ``anchor_date`` and
  never resets; bars before it are NaN.
* The timeframe comes from ``bars.attrs["timeframe"]`` (set by ``SeriesLoader``); without it
  it is inferred from the bar spacing.

Bands
-----

``bands=(1, 2, 3)`` adds ``upper_k`` / ``lower_k`` columns at ``vwap +/- k * sd``, where ``sd``
is the volume-weighted standard deviation of the source since the anchor (the TradingView
definition). With bands the output is a DataFrame (``vwap``, ``upper_1``, ``lower_1``, ...);
without, a Series. Bars where no volume has traded since the anchor (e.g. indices, which
have zero volume on Kite) are NaN.
"""

from __future__ import annotations

from datetime import date
from typing import Literal, Self

import numpy as np
import pandas as pd
from pydantic import Field, model_validator

from backtestlab.core.bars import price_series
from backtestlab.core.enums import PriceSource
from backtestlab.core.interfaces import Indicator, SourcedParams
from backtestlab.core.market import IST_NAME
from backtestlab.core.registry import register_indicator
from backtestlab.core.timeframe import Timeframe

Anchor = Literal["auto", "session", "week", "month", "quarter", "year", "custom_date"]

AUTO_ANCHOR: dict[str, Anchor] = {
    "intraday": "session",
    Timeframe.D1.value: "month",
    Timeframe.W1.value: "quarter",
    Timeframe.MN1.value: "year",
}
# How long each anchor / bar is, for rejecting anchors that would reset on every bar.
_RANK = {"intraday": -1, "session": 0, "1D": 0, "week": 1, "1W": 1, "month": 2, "1M": 2,
         "quarter": 3, "year": 4}  # fmt: skip
_PERIOD = {"week": "W-SUN", "month": "M", "quarter": "Q-DEC", "year": "Y-DEC"}


class VwapParams(SourcedParams):
    source: PriceSource = Field(default=PriceSource.HLC3, description="Price to compute on")
    anchor: Anchor = Field(default="auto", description="Reset period; auto picks per timeframe")
    anchor_date: date | None = Field(default=None, description="Start date for custom_date")
    bands: tuple[float, ...] = Field(default=(), description="Std-dev band multipliers, e.g. 1,2,3")

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.anchor == "custom_date") != (self.anchor_date is not None):
            raise ValueError("anchor_date is required with anchor=custom_date, and only then")
        if any(k <= 0 for k in self.bands):
            raise ValueError("band multipliers must be positive")
        if len(set(self.bands)) != len(self.bands):
            raise ValueError("band multipliers must be distinct")
        return self


def bar_kind(bars: pd.DataFrame) -> str:
    """``"intraday"``, ``"1D"``, ``"1W"`` or ``"1M"`` from attrs, else from bar spacing."""
    tf_text = bars.attrs.get("timeframe")
    if tf_text:
        tf = Timeframe.parse(str(tf_text))
        return "intraday" if tf.is_intraday else tf.value
    idx = pd.DatetimeIndex(bars.index)
    if len(idx) < 2:
        return "intraday"
    if pd.Index(idx.date).has_duplicates:
        return "intraday"
    gap_days = float(np.median(np.diff(idx.as_unit("ns").asi8))) / 86_400e9
    if gap_days <= 4:
        return Timeframe.D1.value
    return Timeframe.W1.value if gap_days <= 10 else Timeframe.MN1.value


def _label(k: float) -> str:
    return str(int(k)) if float(k).is_integer() else str(k)


@register_indicator("vwap")
class VWAP(Indicator[VwapParams]):
    """Session VWAP intraday, anchored VWAP (week/month/quarter/year/date) on 1D+; std bands."""

    params_model = VwapParams

    def resolve_anchor(self, bars: pd.DataFrame) -> Anchor:
        """The anchor used for these bars (``auto`` resolved, invalid combinations rejected)."""
        kind = bar_kind(bars)
        anchor = self.params.anchor
        if anchor == "auto":
            return AUTO_ANCHOR[kind]
        if anchor != "custom_date" and _RANK[anchor] <= _RANK[kind]:
            tf = "intraday" if kind == "intraday" else kind
            raise ValueError(
                f"VWAP anchor {anchor!r} resets on every {tf} bar, so it would just equal the "
                f"source price; use a longer anchor (auto uses {AUTO_ANCHOR[kind]!r})"
            )
        return anchor

    def compute(self, bars: pd.DataFrame) -> pd.Series | pd.DataFrame:
        anchor = self.resolve_anchor(bars)
        local = pd.DatetimeIndex(bars.index).tz_convert(IST_NAME).tz_localize(None)
        valid = np.ones(len(bars), dtype=bool)
        key: pd.Index
        if anchor == "session":
            key = pd.Index(local.normalize())
        elif anchor == "custom_date":
            assert self.params.anchor_date is not None  # enforced by VwapParams
            valid = np.asarray(local.normalize() >= pd.Timestamp(self.params.anchor_date))
            key = pd.Index(valid.astype(int))  # 0 = before the anchor (masked to NaN)
        else:
            key = pd.Index(local.to_period(_PERIOD[anchor]))

        price = price_series(bars, self.params.source).to_numpy(dtype=float)
        vol = np.where(valid, bars["volume"].to_numpy(dtype=float), 0.0)
        frame = pd.DataFrame({"p": price, "v": vol, "k": key}, index=bars.index)
        # Centre on the anchor's first price so the variance does not lose precision.
        p0 = frame.groupby("k")["p"].transform("first").to_numpy()
        d = price - p0
        g = pd.DataFrame({"v": vol, "dv": d * vol, "d2v": d * d * vol, "k": frame["k"]})
        cum = g.groupby("k")[["v", "dv", "d2v"]].cumsum().to_numpy()
        cum_v, cum_dv, cum_d2v = cum[:, 0], cum[:, 1], cum[:, 2]
        with np.errstate(divide="ignore", invalid="ignore"):
            mean_d = np.where(cum_v > 0, cum_dv / cum_v, np.nan)
            var = np.where(cum_v > 0, cum_d2v / cum_v - mean_d * mean_d, np.nan)
        vwap = np.where(valid, p0 + mean_d, np.nan)
        if not self.params.bands:
            return pd.Series(vwap, index=bars.index, name="vwap")
        sd = np.sqrt(np.clip(var, 0.0, None))
        out = {"vwap": vwap}
        for k in sorted(self.params.bands):
            out[f"upper_{_label(k)}"] = vwap + k * sd
            out[f"lower_{_label(k)}"] = vwap - k * sd
        return pd.DataFrame(out, index=bars.index)
