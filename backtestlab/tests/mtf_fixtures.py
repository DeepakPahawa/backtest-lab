"""Synthetic RELIANCE history shaped exactly like Kite's: 60minute bars at 09:15..15:15 on
every NSE trading day, and daily bars (labelled at midnight) that aggregate them."""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.market import IST
from backtestlab.core.models import Instrument
from backtestlab.data.calendar import TradingCalendar
from backtestlab.data.timeframes import KITE_H1_STARTS
from backtestlab.sdk.testing import daily_from_h1

RELIANCE = Instrument(
    instrument_token=738561,
    tradingsymbol="RELIANCE",
    exchange=Exchange.NSE,
    segment=Segment.EQUITY,
)


def ist(text: str) -> pd.Timestamp:
    return pd.Timestamp(text, tz="Asia/Kolkata")


def kite_h1(
    start: date, end: date, calendar: TradingCalendar, *, seed: int = 7, base: float = 2500.0
) -> pd.DataFrame:
    """Random-walk 60minute bars on Kite's session-anchored grid for regular sessions."""
    stamps = [
        datetime.combine(d, t, tzinfo=IST)
        for d in calendar.sessions(start, end)
        for t in KITE_H1_STARTS
    ]
    rng = np.random.default_rng(seed)
    n = len(stamps)
    close = base * np.exp(np.cumsum(rng.normal(0.0, 0.004, n)))
    open_ = np.r_[base, close[:-1]] * (1 + rng.normal(0.0, 0.0005, n))
    hi = np.maximum(open_, close) * (1 + np.abs(rng.normal(0.0, 0.001, n)))
    lo = np.minimum(open_, close) * (1 - np.abs(rng.normal(0.0, 0.001, n)))
    vol = rng.integers(50_000, 500_000, n).astype(float)
    idx = pd.DatetimeIndex(stamps).as_unit("ns")
    return pd.DataFrame(
        {
            "open": open_.round(2),
            "high": hi.round(2),
            "low": lo.round(2),
            "close": close.round(2),
            "volume": vol,
        },
        index=idx,
    )


__all__ = ["RELIANCE", "daily_from_h1", "ist", "kite_h1"]
