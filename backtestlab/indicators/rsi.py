"""Relative Strength Index (Wilder's smoothing)."""

from __future__ import annotations

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.bars import price_series
from backtestlab.core.interfaces import Indicator, SourcedParams
from backtestlab.core.registry import register_indicator


class RsiParams(SourcedParams):
    period: int = Field(default=14, ge=1)


@register_indicator("rsi")
class RSI(Indicator[RsiParams]):
    """Wilder's RSI: the first average is a simple mean of ``period`` changes, then
    ``avg = (avg * (period - 1) + x) / period``. NaN for the first ``period`` bars."""

    params_model = RsiParams

    def compute(self, bars: pd.DataFrame) -> pd.Series:
        n = self.params.period
        price = price_series(bars, self.params.source).to_numpy(dtype=float)
        out = np.full(len(price), np.nan)
        if len(price) <= n:
            return pd.Series(out, index=bars.index, name="rsi")
        delta = np.diff(price)
        gain = np.clip(delta, 0.0, None)
        loss = np.clip(-delta, 0.0, None)
        avg_g, avg_l = gain[:n].mean(), loss[:n].mean()
        out[n] = _rsi(avg_g, avg_l)
        for i in range(n, len(delta)):
            avg_g = (avg_g * (n - 1) + gain[i]) / n
            avg_l = (avg_l * (n - 1) + loss[i]) / n
            out[i + 1] = _rsi(avg_g, avg_l)
        return pd.Series(out, index=bars.index, name="rsi")

    def warmup_bars(self) -> int:
        return self.params.period


def _rsi(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
