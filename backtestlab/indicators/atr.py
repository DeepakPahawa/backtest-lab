"""Average True Range (the worked example in docs/indicators.md)."""

from __future__ import annotations

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.interfaces import Indicator, Params
from backtestlab.core.registry import register_indicator
from backtestlab.indicators.smoothing import rma


class AtrParams(Params):  # no `source`: true range is defined on high/low/close
    length: int = Field(default=14, ge=1, description="Wilder smoothing length")


@register_indicator("atr")
class ATR(Indicator[AtrParams]):
    """Wilder's Average True Range: RMA of max(high-low, |high-prev close|, |low-prev close|)."""

    params_model = AtrParams

    def compute(self, bars: pd.DataFrame) -> pd.Series:
        high, low, close = (bars[c].to_numpy(dtype=float) for c in ("high", "low", "close"))
        prev = np.r_[np.nan, close[:-1]]  # bar 0 has no previous close: TR undefined
        tr = np.fmax(high - low, np.fmax(np.abs(high - prev), np.abs(low - prev)))
        tr[0] = np.nan
        return pd.Series(rma(tr, self.params.length), index=bars.index, name="atr")

    @property
    def warmup_bars(self) -> int:
        return self.params.length
