"""Market calendar constants and timezone helpers. All timestamps are Asia/Kolkata."""

from __future__ import annotations

from datetime import datetime, time
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import AfterValidator

IST = ZoneInfo("Asia/Kolkata")
IST_NAME = "Asia/Kolkata"

SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)


class NaiveDatetimeError(ValueError):
    """Raised when a timezone-naive datetime reaches the domain layer."""


def to_ist(dt: datetime) -> datetime:
    """Convert an aware datetime to IST. Naive datetimes are rejected, never guessed."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise NaiveDatetimeError(f"Timestamp {dt.isoformat()} has no timezone; expected IST")
    return dt.astimezone(IST)


def in_session(dt: datetime) -> bool:
    """True when ``dt`` falls inside the regular 09:15-15:30 IST session (inclusive)."""
    local = to_ist(dt).time()
    return SESSION_OPEN <= local <= SESSION_CLOSE


ISTDatetime = Annotated[datetime, AfterValidator(to_ist)]
"""A pydantic field type that requires an aware datetime and stores it in IST."""
