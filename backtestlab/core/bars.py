"""OHLCV bar frames: validation, price sources, and a lookahead-safe view.

A bar frame is a ``pd.DataFrame`` indexed by a tz-aware ``DatetimeIndex`` in Asia/Kolkata
(the bar's *open* time) with float columns ``open, high, low, close, volume`` and optional ``oi``.
"""

from __future__ import annotations

import functools
import weakref
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import numpy as np
import pandas as pd

from backtestlab.core.enums import PriceSource
from backtestlab.core.market import IST_NAME
from backtestlab.core.models import Candle
from backtestlab.core.timeframe import Timeframe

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


_COLUMN_CACHE: dict[int, tuple[weakref.ref[pd.DataFrame], dict[str, np.ndarray[Any, Any]]]] = {}
"""Per-frame numpy columns, so ``BarView.value`` is an array index instead of a pandas lookup
(the hot path of every event-loop backtest). Entries drop when their frame is collected."""


def _evict(key: int, _ref: object) -> None:
    _COLUMN_CACHE.pop(key, None)


def column_array(df: pd.DataFrame, column: str) -> np.ndarray[Any, Any]:
    """``df[column]`` as a cached numpy array. Frames behind a :class:`BarView` are read-only
    by contract, so the cached copy cannot go stale."""
    key = id(df)
    entry = _COLUMN_CACHE.get(key)
    if entry is None or entry[0]() is not df:
        entry = (weakref.ref(df, functools.partial(_evict, key)), {})
        _COLUMN_CACHE[key] = entry
    arrays = entry[1]
    arr = arrays.get(column)
    if arr is None:
        arr = arrays[column] = df[column].to_numpy()
    return arr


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
    def bar_end(self) -> datetime:
        """When the current bar completes (frames from the timeframe loader carry ``bar_end``;
        the bar's start is :attr:`timestamp`)."""
        if "bar_end" not in self._df.columns:
            raise KeyError("This bar frame has no bar_end column")
        return pd.Timestamp(self._df["bar_end"].iloc[self._i]).to_pydatetime()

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
        return float(column_array(self._df, column)[self._i - ago])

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


class BarSeries:
    """A validated bar frame for one instrument and timeframe.

    Thin wrapper so the instrument/timeframe travel with the data. The frame is validated on
    construction and exposed read-only through :attr:`frame` (a copy) or :meth:`view`.
    """

    __slots__ = ("_df", "instrument", "timeframe")

    def __init__(self, instrument: str, timeframe: Timeframe, df: pd.DataFrame) -> None:
        self.instrument = instrument
        self.timeframe = timeframe
        self._df = validate_bars(df)

    @classmethod
    def from_candles(
        cls, instrument: str, timeframe: Timeframe, candles: Iterable[Candle]
    ) -> BarSeries:
        rows = [c.model_dump() for c in candles]
        columns = [*REQUIRED_COLUMNS, *OPTIONAL_COLUMNS]
        if not rows:
            empty = pd.DataFrame(
                {c: pd.Series(dtype=float) for c in columns},
                index=pd.DatetimeIndex([], tz=IST_NAME),
            )
            return cls(instrument, timeframe, empty)
        df = pd.DataFrame(rows).set_index("timestamp")
        df.index = pd.DatetimeIndex(df.index).tz_convert(IST_NAME).rename(None)
        if df["oi"].isna().all():
            df = df.drop(columns="oi")
        return cls(instrument, timeframe, df.astype(float))

    @property
    def frame(self) -> pd.DataFrame:
        return self._df.copy()

    @property
    def index(self) -> pd.DatetimeIndex:
        return cast(pd.DatetimeIndex, self._df.index)

    @property
    def has_oi(self) -> bool:
        return "oi" in self._df.columns

    def __len__(self) -> int:
        return len(self._df)

    def view(self, i: int) -> BarView:
        return BarView(self._df, i)

    def candles(self) -> Iterator[Candle]:
        for i in range(len(self._df)):
            r = bar_row(self._df, i)
            yield Candle(
                timestamp=r.timestamp,
                open=r.open,
                high=r.high,
                low=r.low,
                close=r.close,
                volume=r.volume,
                oi=r.oi,
            )

    def __repr__(self) -> str:
        span = f"{self.index[0]} -> {self.index[-1]}" if len(self) else "empty"
        return f"BarSeries({self.instrument!r}, {self.timeframe.value}, {len(self)} bars, {span})"
