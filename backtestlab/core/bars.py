"""OHLCV bar frames: validation, price sources, and a lookahead-safe view.

A bar frame is a ``pd.DataFrame`` indexed by a tz-aware ``DatetimeIndex`` in Asia/Kolkata
(the bar's *open* time) with float columns ``open, high, low, close, volume`` and optional ``oi``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import cast

import numpy as np
import pandas as pd

from backtestlab.core.enums import PriceSource
from backtestlab.core.market import IST_NAME

OHLC_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close")
REQUIRED_COLUMNS: tuple[str, ...] = (*OHLC_COLUMNS, "volume")
OPTIONAL_COLUMNS: tuple[str, ...] = ("oi",)


class BarValidationError(ValueError):
    """Raised when a bar frame breaks the bar-frame contract."""


def validate_bars(df: pd.DataFrame) -> pd.DataFrame:
    """Check the bar-frame contract and return ``df`` unchanged. Raises ``BarValidationError``."""
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        raise BarValidationError("Bar index must be a DatetimeIndex")
    if idx.tz is None:
        raise BarValidationError("Bar index is timezone-naive; expected Asia/Kolkata")
    if str(idx.tz) != IST_NAME:
        raise BarValidationError(f"Bar index timezone is {idx.tz}; expected {IST_NAME}")
    if not idx.is_monotonic_increasing:
        raise BarValidationError("Bar index is not sorted ascending")
    if idx.has_duplicates:
        raise BarValidationError("Bar index has duplicate timestamps")
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise BarValidationError(f"Bar frame is missing columns: {', '.join(missing)}")
    if len(df) == 0:
        return df
    ohlc = df[list(OHLC_COLUMNS)]
    if ohlc.isna().to_numpy().any():
        raise BarValidationError("OHLC values contain NaN")
    if (ohlc.to_numpy() <= 0).any():
        raise BarValidationError("OHLC values must be positive")
    body_hi = np.maximum(df["open"].to_numpy(), df["close"].to_numpy())
    body_lo = np.minimum(df["open"].to_numpy(), df["close"].to_numpy())
    if (df["high"].to_numpy() < body_hi).any() or (df["low"].to_numpy() > body_lo).any():
        raise BarValidationError(
            "Found bars where high < max(open, close) or low > min(open, close)"
        )
    if (df["volume"].to_numpy() < 0).any():
        raise BarValidationError("Volume must be non-negative")
    return df


def price_series(df: pd.DataFrame, source: PriceSource) -> pd.Series:
    """The price series an indicator runs on."""
    match source:
        case PriceSource.OPEN | PriceSource.HIGH | PriceSource.LOW | PriceSource.CLOSE:
            out = df[source.value]
        case PriceSource.HL2:
            out = (df["high"] + df["low"]) / 2.0
        case PriceSource.HLC3:
            out = (df["high"] + df["low"] + df["close"]) / 3.0
        case PriceSource.OHLC4:
            out = (df["open"] + df["high"] + df["low"] + df["close"]) / 4.0
    return out.rename(source.value)


@dataclass(frozen=True, slots=True)
class BarRow:
    """One bar as plain values (what a fill model sees for the bar it fills on)."""

    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    oi: float | None = None


class LookaheadError(IndexError):
    """Raised when code tries to read a bar after the current one."""


class BarView:
    """Read-only window over a bar frame that ends at the current bar ``i``.

    Strategies receive a ``BarView`` in ``on_bar``; nothing after bar ``i`` is reachable.
    """

    __slots__ = ("_df", "_i")

    def __init__(self, df: pd.DataFrame, i: int) -> None:
        if not 0 <= i < len(df):
            raise IndexError(f"Bar index {i} out of range for {len(df)} bars")
        self._df = df
        self._i = i

    @property
    def i(self) -> int:
        return self._i

    def __len__(self) -> int:
        return self._i + 1

    @property
    def timestamp(self) -> datetime:
        return cast(datetime, self._df.index[self._i].to_pydatetime())

    @property
    def frame(self) -> pd.DataFrame:
        """Bars ``0..i`` inclusive, as a copy so callers cannot write into the source."""
        return self._df.iloc[: self._i + 1].copy()

    def series(self, column: str) -> pd.Series:
        """Column values for bars ``0..i`` inclusive."""
        return self._df[column].iloc[: self._i + 1].copy()

    def value(self, column: str, ago: int = 0) -> float:
        """Value of ``column`` ``ago`` bars before the current one (0 = current bar)."""
        if ago < 0:
            raise LookaheadError(f"ago={ago} would read a future bar")
        if ago > self._i:
            raise IndexError(f"ago={ago} is before the first bar")
        return float(self._df[column].to_numpy()[self._i - ago])

    def __getitem__(self, column: str) -> float:
        return self.value(column)

    def row(self, ago: int = 0) -> BarRow:
        if ago < 0:
            raise LookaheadError(f"ago={ago} would read a future bar")
        if ago > self._i:
            raise IndexError(f"ago={ago} is before the first bar")
        return bar_row(self._df, self._i - ago)


def bar_row(df: pd.DataFrame, i: int) -> BarRow:
    r = df.iloc[i]
    oi = r.get("oi")
    return BarRow(
        timestamp=cast(datetime, df.index[i].to_pydatetime()),
        open=float(r["open"]),
        high=float(r["high"]),
        low=float(r["low"]),
        close=float(r["close"]),
        volume=float(r["volume"]),
        oi=None if oi is None or pd.isna(oi) else float(oi),
    )
