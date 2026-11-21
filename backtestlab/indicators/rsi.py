"""Relative Strength Index (Wilder's smoothing)."""

from __future__ import annotations

from typing import Self

import numpy as np
import pandas as pd
from pydantic import Field, model_validator

from backtestlab.core.bars import price_series
from backtestlab.core.interfaces import Indicator, SourcedParams
from backtestlab.core.registry import register_indicator
from backtestlab.indicators.signals import crossover, crossunder
from backtestlab.indicators.smoothing import rma


class RsiParams(SourcedParams):
    length: int = Field(default=14, ge=1, description="Wilder smoothing length")
    overbought: float | None = Field(
        default=70.0, ge=0, le=100, description="Level for overbought()/exit helpers"
    )
    oversold: float | None = Field(
        default=30.0, ge=0, le=100, description="Level for oversold()/entry helpers"
    )

    @model_validator(mode="after")
    def _levels(self) -> Self:
        ob, os_ = self.overbought, self.oversold
        if ob is not None and os_ is not None and os_ >= ob:
            raise ValueError("oversold must be below overbought")
        return self


@register_indicator("rsi")
class RSI(Indicator[RsiParams]):
    """Wilder's RSI on the source, smoothed with RMA (SMA-seeded); levels for signal helpers.

    Average gain/loss start as the simple mean of the first ``length`` changes, then
    ``avg = (avg * (length - 1) + x) / length``. NaN for the first ``length`` bars. A window
    with no losses is 100, with no moves at all 50.
    """

    params_model = RsiParams

    def compute(self, bars: pd.DataFrame) -> pd.Series:
        n = self.params.length
        price = price_series(bars, self.params.source).to_numpy(dtype=float)
        delta = np.r_[np.nan, np.diff(price)]
        avg_gain = rma(np.where(np.isnan(delta), np.nan, np.clip(delta, 0.0, None)), n)
        avg_loss = rma(np.where(np.isnan(delta), np.nan, np.clip(-delta, 0.0, None)), n)
        with np.errstate(divide="ignore", invalid="ignore"):
            rsi = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
        rsi = np.where((avg_loss == 0.0) & (avg_gain > 0.0), 100.0, rsi)
        rsi = np.where((avg_loss == 0.0) & (avg_gain == 0.0), 50.0, rsi)
        return pd.Series(rsi, index=bars.index, name="rsi")

    @property
    def warmup_bars(self) -> int:
        return self.params.length

    # ------------------------------------------------------------------ signal helpers

    def _level(self, which: str) -> float:
        level = getattr(self.params, which)
        if level is None:
            raise ValueError(f"RSI {which} level is not set in params")
        return float(level)

    def overbought(self, rsi: pd.Series) -> pd.Series:
        """True while RSI is above the overbought level."""
        return rsi > self._level("overbought")

    def oversold(self, rsi: pd.Series) -> pd.Series:
        """True while RSI is below the oversold level."""
        return rsi < self._level("oversold")

    def exits_oversold(self, rsi: pd.Series) -> pd.Series:
        """True on the bar RSI crosses back up through the oversold level."""
        return crossover(rsi, self._level("oversold"))

    def exits_overbought(self, rsi: pd.Series) -> pd.Series:
        """True on the bar RSI crosses back down through the overbought level."""
        return crossunder(rsi, self._level("overbought"))
