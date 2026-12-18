"""Volume Profile service: source choice per period, completeness and levels (synthetic bars)."""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core.market import IST, IST_NAME
from backtestlab.data.calendar import TradingCalendar
from backtestlab.services.volume_profile import Clock, VolumeProfileRequest, compute_profiles


def intraday(days: list[str], freq: str, per_day: int, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.DatetimeIndex(
        [
            ts
            for d in days
            for ts in pd.date_range(f"{d} 09:15", periods=per_day, freq=freq, tz=IST_NAME)
        ]
    )
    close = 100 + rng.normal(0, 0.5, len(idx)).cumsum()
    return pd.DataFrame(
        {"open": close, "high": close + 0.5, "low": close - 0.5, "close": close,
         "volume": rng.integers(100, 1000, len(idx)).astype(float)},
        index=idx,
    )  # fmt: skip


def daily_of(bars: pd.DataFrame) -> pd.DataFrame:
    day = pd.DatetimeIndex(bars.index).normalize()
    agg = bars.groupby(day).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    return agg


DAYS = ["2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02"]
H1 = intraday(DAYS, "1h", 7)
D1 = daily_of(H1)
CAL = TradingCalendar(holidays=[])
AFTER = Clock(datetime(2024, 3, 1, 9, 0, tzinfo=IST), CAL)


def at(y: int, mo: int, d: int, h: int, mi: int, updated: datetime | None = None) -> Clock:
    return Clock(datetime(y, mo, d, h, mi, tzinfo=IST), CAL, updated)


def test_day_profiles_use_finest_full_source() -> None:
    m5 = intraday(DAYS[3:], "5min", 75, seed=2)  # 5min only for the last two days
    m5_partial = intraday(DAYS[2:3], "5min", 74, seed=3)[5:]  # missing the open: not full
    req = VolumeProfileRequest(symbol="X", period="day", count=5)
    res = compute_profiles(req, D1, pd.concat([m5_partial, m5]), H1, AFTER)
    assert [p.source for p in res.profiles] == ["1H", "1H", "1H", "5min", "5min"]
    assert [p.bars for p in res.profiles] == [7, 7, 7, 75, 75]
    for p in res.profiles:
        assert p.poc is not None
        assert p.val is not None
        assert p.vah is not None
        assert p.val <= p.poc <= p.vah
        assert len(p.rows) == 40
        inside = sum(r.volume for r in p.rows if r.in_value_area)
        assert inside >= 0.7 * sum(r.volume for r in p.rows) - 1e-6


def test_single_daily_bar_gives_no_profile_but_month_does() -> None:
    day = compute_profiles(
        VolumeProfileRequest(symbol="X", period="day", count=2), D1, None, None, AFTER
    )
    assert all(p.source == "1D" and p.poc is None and p.rows == [] for p in day.profiles)
    assert day.levels is None
    month = compute_profiles(
        VolumeProfileRequest(symbol="X", period="month", count=2), D1, None, None, AFTER
    )
    assert [p.start.isoformat() for p in month.profiles] == ["2024-01-29", "2024-02-01"]
    assert all(p.poc is not None for p in month.profiles)
    # February's data stops on the 2nd: it is never complete, however late the clock is.
    assert [p.complete for p in month.profiles] == [True, False]


def test_in_progress_period_never_feeds_levels() -> None:
    now = at(2024, 2, 2, 12, 0)  # February still running
    res = compute_profiles(
        VolumeProfileRequest(symbol="X", period="month", count=2), D1, None, H1, now
    )
    assert [p.complete for p in res.profiles] == [True, False]
    assert res.levels is not None
    assert res.levels.period_start.isoformat() == "2024-01-29"
    assert res.levels.poc == res.profiles[0].poc
    assert res.levels.last_close == pytest.approx(float(D1["close"].iloc[-1]))
    assert res.levels.last_is_close is False  # 2 Feb's session is still open at noon
    # Same-day: a day is complete only after 15:30.
    day = compute_profiles(
        VolumeProfileRequest(symbol="X", period="day", count=1), D1, None, H1, now
    )
    assert day.profiles[0].complete is False
    assert day.levels is None


def test_last_scheduled_session_completes_a_period_only_after_close_and_write() -> None:
    # The week of 29 Jan ends on Fri 2 Feb (last scheduled session).
    req = VolumeProfileRequest(symbol="X", period="week", count=1)
    assert compute_profiles(req, D1, None, H1, at(2024, 2, 2, 16, 0)).profiles[0].complete
    # Data written at 14:00 that day is a mid-session copy: not final.
    stale = at(2024, 2, 2, 16, 0, updated=datetime(2024, 2, 2, 14, 0, tzinfo=IST))
    res = compute_profiles(req, D1, None, H1, stale)
    assert res.profiles[0].complete is False
    assert res.levels is None


def test_as_of_inside_a_period_is_not_complete() -> None:
    """A historical view cut mid-month must not treat that month as final."""
    cut = D1[D1.index < pd.Timestamp("2024-02-02", tz=IST_NAME)]
    as_of = at(2024, 2, 1, 23, 59)
    res = compute_profiles(
        VolumeProfileRequest(symbol="X", period="month", count=2), cut, None, H1, as_of
    )
    assert [p.complete for p in res.profiles] == [True, False]
    assert res.levels is not None
    assert res.levels.period_start.isoformat() == "2024-01-29"


def test_request_validation() -> None:
    with pytest.raises(ValidationError):
        VolumeProfileRequest(symbol="X", count=0)
    with pytest.raises(ValidationError):
        VolumeProfileRequest.model_validate({"symbol": "X", "period": "year"})
