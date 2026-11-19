"""Time helpers for the data layer. Everything is Asia/Kolkata."""

from __future__ import annotations

from datetime import date, datetime, time

import pandas as pd

from backtestlab.core.market import IST, IST_NAME


def now_ist() -> datetime:
    return datetime.now(IST)


def as_ist(value: datetime | date | str) -> datetime:
    """An aware IST datetime from a datetime, a date (midnight) or an ISO string.

    Naive datetimes / strings are taken to be IST wall-clock time (that is how users type
    dates on the command line and how Kite reports them).
    """
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        value = datetime.combine(value, time(0, 0))
    if value.tzinfo is None:
        return value.replace(tzinfo=IST)
    return value.astimezone(IST)


def ist_index(values: object) -> pd.DatetimeIndex:
    """A tz-aware IST DatetimeIndex from Kite / file timestamps (naive means IST)."""
    idx = pd.DatetimeIndex(pd.to_datetime(values))  # type: ignore[call-overload]
    if idx.tz is None:
        return idx.tz_localize(IST_NAME)
    return idx.tz_convert(IST_NAME)


def kite_str(dt: datetime) -> str:
    """Kite's ``yyyy-mm-dd HH:MM:SS`` in IST wall-clock time."""
    return as_ist(dt).strftime("%Y-%m-%d %H:%M:%S")
