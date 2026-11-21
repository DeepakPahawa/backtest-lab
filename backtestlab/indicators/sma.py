"""Simple moving average."""

from __future__ import annotations

import pandas as pd
from pydantic import Field

from backtestlab.core.bars import price_series
from backtestlab.core.interfaces import Indicator, SourcedParams
from backtestlab.core.registry import register_indicator
from backtestlab.indicators.smoothing import sma


class SmaParams(SourcedParams):
    length: int = Field(default=20, ge=1, description="Bars averaged")


@register_indicator("sma")
class SMA(Indicator[SmaParams]):
    """Simple moving average of the source over ``length`` bars."""

    params_model = SmaParams

    def compute(self, bars: pd.DataFrame) -> pd.Series:
        price = price_series(bars, self.params.source).to_numpy(dtype=float)
        return pd.Series(sma(price, self.params.length), index=bars.index, name="sma")

    @property
    def warmup_bars(self) -> int:
        return self.params.length - 1
