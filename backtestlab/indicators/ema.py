"""Exponential moving average."""

from __future__ import annotations

import pandas as pd
from pydantic import Field

from backtestlab.core.bars import price_series
from backtestlab.core.interfaces import Indicator, SourcedParams
from backtestlab.core.registry import register_indicator
from backtestlab.indicators.smoothing import ema


class EmaParams(SourcedParams):
    length: int = Field(default=20, ge=1, description="Span; alpha = 2 / (length + 1)")


@register_indicator("ema")
class EMA(Indicator[EmaParams]):
    """Exponential moving average, seeded with the SMA of the first ``length`` values.

    Seeding choice: the first EMA value (bar ``length - 1``) is the simple mean of the first
    ``length`` source values, then ``ema = prev + alpha * (x - prev)``. This matches TA-Lib and
    TradingView and makes the output independent of how much earlier history was loaded,
    unlike seeding with the first price (pandas ``ewm(adjust=False)``).
    """

    params_model = EmaParams

    def compute(self, bars: pd.DataFrame) -> pd.Series:
        price = price_series(bars, self.params.source).to_numpy(dtype=float)
        return pd.Series(ema(price, self.params.length), index=bars.index, name="ema")

    @property
    def warmup_bars(self) -> int:
        return self.params.length - 1
