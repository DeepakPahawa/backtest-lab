from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import pandas as pd
import pytest

from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import DEFAULT_INTERVAL_LIMITS
from backtestlab.data.instruments import InstrumentMaster
from backtestlab.data.kite_fetcher import ONE_SECOND, chunk_ranges, plan_ranges
from backtestlab.data.store import ParquetStore


def ist(y: int, m: int, d: int, hh: int = 0, mm: int = 0, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=IST)


@pytest.mark.parametrize(
    ("interval", "start", "end", "expected"),
    [
        ("day", ist(2020, 1, 1), ist(2024, 12, 31, 23, 59, 59), 1),  # 5y < 2000 days
        ("day", ist(2015, 1, 1), ist(2024, 12, 31), 2),
        ("60minute", ist(2023, 1, 1), ist(2024, 12, 31), 2),  # 2y / 400 days
        ("minute", ist(2024, 1, 1), ist(2024, 12, 31), 7),  # 366 days / 60
        ("5minute", ist(2024, 1, 1), ist(2024, 4, 9, 23, 59, 59), 1),  # exactly 100 days
        ("5minute", ist(2024, 1, 1), ist(2024, 4, 10), 2),
    ],
)
def test_chunk_counts(interval: str, start: datetime, end: datetime, expected: int) -> None:
    chunks = chunk_ranges(start, end, DEFAULT_INTERVAL_LIMITS[interval])
    assert len(chunks) == expected


@pytest.mark.parametrize("max_days", [1, 7, 60, 100, 400, 2000])
def test_chunks_contiguous_within_limit(max_days: int) -> None:
    start, end = ist(2019, 3, 7, 9, 15), ist(2024, 8, 1, 15, 30)
    chunks = chunk_ranges(start, end, max_days)
    assert chunks[0][0] == start
    assert chunks[-1][1] == end
    for (_, e1), (s2, _) in itertools.pairwise(chunks):
        assert s2 == e1 + ONE_SECOND  # no gap, no overlap
    for s, e in chunks:
        assert s <= e
        assert e - s < timedelta(days=max_days)


def test_chunk_edge_cases() -> None:
    assert chunk_ranges(ist(2024, 1, 2), ist(2024, 1, 1), 60) == []
    one = ist(2024, 1, 1, 10)
    assert chunk_ranges(one, one, 60) == [(one, one)]
    with pytest.raises(ValueError, match="positive"):
        chunk_ranges(one, one, 0)


def test_naive_dates_are_ist() -> None:
    (s, _e), *_ = chunk_ranges(datetime(2024, 1, 1), datetime(2024, 1, 5), 60)  # noqa: DTZ001
    assert s.tzinfo is not None
    assert s.utcoffset() == timedelta(hours=5, minutes=30)


def _bars(start: str, n: int) -> pd.DataFrame:
    idx = pd.date_range(start, periods=n, freq="D", tz="Asia/Kolkata")
    return pd.DataFrame(
        {"open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5, "volume": 1.0}, index=idx
    )


def test_plan_ranges_incremental(store: ParquetStore, master: InstrumentMaster) -> None:
    from backtestlab.core.enums import Exchange

    rel = master.get(Exchange.NSE, "RELIANCE")
    start, end = ist(2024, 1, 1), ist(2024, 3, 1)
    assert plan_ranges(store, rel, Timeframe.D1, start, end) == [(start, end)]

    store.write(rel, Timeframe.D1, _bars("2024-01-10", 20))  # 01-10 .. 01-29
    first, last = ist(2024, 1, 10), ist(2024, 1, 29)
    assert plan_ranges(store, rel, Timeframe.D1, start, end) == [
        (start, first - ONE_SECOND),
        (last + ONE_SECOND, end),  # last bar was complete when written
    ]
    # Ending on the last stored day: no newer bar can exist yet.
    assert plan_ranges(store, rel, Timeframe.D1, start, last + timedelta(hours=23)) == [
        (start, first - ONE_SECOND)
    ]
    # Entirely inside the stored range: nothing to fetch.
    assert plan_ranges(store, rel, Timeframe.D1, ist(2024, 1, 12), ist(2024, 1, 20)) == []
    # --force ignores the store.
    assert plan_ranges(store, rel, Timeframe.D1, start, end, force=True) == [(start, end)]
    # Once the head was requested (e.g. before a listing date), it is not asked again.
    store.write(rel, Timeframe.D1, _bars("2024-01-10", 0), requested_from=start)
    assert plan_ranges(store, rel, Timeframe.D1, start, end) == [(last + ONE_SECOND, end)]
    # Written mid-session on the last bar's own day: that bar was partial, refetch it.
    with store.meta.tx() as c:
        c.execute("UPDATE series SET updated_at = ?", (ist(2024, 1, 29, 11, 0).isoformat(),))
    assert plan_ranges(store, rel, Timeframe.D1, start, end) == [(last, end)]
    assert plan_ranges(store, rel, Timeframe.D1, start, last + timedelta(hours=23)) == [
        (last, last + timedelta(hours=23))
    ]
