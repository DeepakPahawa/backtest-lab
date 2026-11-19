from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest
from kiteconnect import exceptions as kex

from backtestlab.core.enums import Exchange
from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.instruments import InstrumentMaster
from backtestlab.data.kite_auth import TokenExpiredError
from backtestlab.data.kite_fetcher import (
    BulkFetcher,
    FetchError,
    KiteDataSource,
    KiteFetcher,
    build_tasks,
)
from backtestlab.data.ratelimit import TokenBucket
from backtestlab.data.store import ParquetStore
from backtestlab.tests.data.conftest import FakeClock
from backtestlab.tests.data.fakes import FakeKite


def ist(y: int, m: int, d: int, hh: int = 0, mm: int = 0, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=IST)


def test_fetch_chunks_requests_within_limits(
    fetcher: KiteFetcher, kite: FakeKite, master: InstrumentMaster, clock: FakeClock
) -> None:
    rel = master.get(Exchange.NSE, "RELIANCE")
    df = fetcher.fetch(rel, Timeframe.H1, ist(2023, 1, 1), ist(2024, 12, 31, 23, 59))
    assert len(kite.calls) == 2  # 2 years of 60minute in 400-day chunks
    assert kite.calls[0]["from"] == "2023-01-01 00:00:00"
    assert kite.calls[0]["interval"] == "60minute"
    assert kite.calls[0]["oi"] is True
    assert kite.calls[1]["from"] == "2024-02-05 00:00:00"
    assert not df.index.has_duplicates
    assert df.index.is_monotonic_increasing
    assert str(pd.DatetimeIndex(df.index).tz) == "Asia/Kolkata"
    assert df.index[0] == ist(2023, 1, 2, 9, 15)
    assert df["oi"].isna().all()  # equity: OI dropped
    assert len(clock.sleeps) == 1  # rate limiter spaced the two requests


def test_derivatives_keep_oi(fetcher: KiteFetcher, master: InstrumentMaster) -> None:
    fut = master.get(Exchange.NFO, "NIFTY24NOVFUT")
    df = fetcher.fetch(fut, Timeframe.D1, ist(2024, 11, 1), ist(2024, 11, 8))
    assert (df["oi"] == 5000).all()


def test_retry_on_rate_limit(
    fetcher: KiteFetcher, kite: FakeKite, master: InstrumentMaster, clock: FakeClock
) -> None:
    kite.fail_on = {1: kex.NetworkException("Too many requests", code=429)}
    rel = master.get(Exchange.NSE, "RELIANCE")
    df = fetcher.fetch(rel, Timeframe.D1, ist(2024, 1, 1), ist(2024, 1, 31))
    assert len(df) > 15
    assert len(kite.calls) == 2
    assert 0.5 in clock.sleeps  # backoff base


def test_token_exception_becomes_token_expired(
    fetcher: KiteFetcher, kite: FakeKite, master: InstrumentMaster
) -> None:
    kite.fail_on = {1: kex.TokenException("Incorrect `api_key` or `access_token`.", code=403)}
    rel = master.get(Exchange.NSE, "RELIANCE")
    with pytest.raises(TokenExpiredError, match="kite login"):
        fetcher.fetch(rel, Timeframe.D1, ist(2024, 1, 1), ist(2024, 1, 31))
    assert len(kite.calls) == 1  # never retried


def test_unsupported_requests(fetcher: KiteFetcher, master: InstrumentMaster) -> None:
    rel = master.get(Exchange.NSE, "RELIANCE")
    with pytest.raises(FetchError, match="resample"):
        fetcher.fetch(rel, Timeframe.H4, ist(2024, 1, 1), ist(2024, 1, 2))
    with pytest.raises(FetchError, match="continuous"):
        fetcher.fetch(rel, Timeframe.D1, ist(2024, 1, 1), ist(2024, 1, 2), continuous=True)
    fut = master.get(Exchange.NFO, "NIFTY24NOVFUT")
    with pytest.raises(FetchError, match="continuous"):
        fetcher.fetch(fut, Timeframe.H1, ist(2024, 1, 1), ist(2024, 1, 2), continuous=True)


def test_limits_come_from_db(db: object, kite: FakeKite, master: InstrumentMaster) -> None:
    from backtestlab.data.db import MetaDB

    assert isinstance(db, MetaDB)
    db.set_max_days("day", 10)
    f = KiteFetcher.from_db(kite, db, limiter=TokenBucket(1000.0), sleep=lambda _s: None)
    rel = master.get(Exchange.NSE, "RELIANCE")
    f.fetch(rel, Timeframe.D1, ist(2024, 1, 1), ist(2024, 1, 31))
    assert len(kite.calls) == 4  # 31 days / 10


# --------------------------------------------------------------------------- bulk + incremental


def test_bulk_fetch_then_rerun_has_nothing_to_do(
    bulk: BulkFetcher, store: ParquetStore, master: InstrumentMaster, kite: FakeKite
) -> None:
    insts = [master.get(Exchange.NSE, s) for s in ("RELIANCE", "TCS")]
    start, end = ist(2020, 1, 1), ist(2024, 12, 31, 23, 59, 59)
    tasks = build_tasks(store, insts, Timeframe.D1, start, end)
    result = bulk.run(bulk.create_job(tasks))
    assert result.ok
    assert result.done == 2
    assert len(kite.calls) == 2  # 5 years of daily: one request each
    n = store.series_info("NSE:RELIANCE", Timeframe.D1)
    assert n is not None
    assert n.rows > 1200
    assert build_tasks(store, insts, Timeframe.D1, start, end) == []


def test_update_refetches_only_tail_without_duplicates(
    bulk: BulkFetcher, store: ParquetStore, master: InstrumentMaster, kite: FakeKite
) -> None:
    rel = master.get(Exchange.NSE, "RELIANCE")
    bulk.run(
        bulk.create_job(
            build_tasks(store, [rel], Timeframe.H1, ist(2024, 1, 1), ist(2024, 6, 30, 23, 59))
        )
    )
    before = store.read(rel, Timeframe.H1)
    kite.calls.clear()
    kite.price_bump = 7.0  # Kite "revises" bars: the refetched last bar must replace the old one
    info = store.series_info(rel.key, Timeframe.H1)
    assert info is not None
    assert info.last_ts is not None
    # Pretend the last fetch happened while the 15:15 bar was still forming.
    with store.meta.tx() as c:
        c.execute("UPDATE series SET updated_at = ?", (ist(2024, 6, 28, 15, 20).isoformat(),))
    tasks = build_tasks(store, [rel], Timeframe.H1, info.last_ts, ist(2024, 7, 31, 23, 59))
    assert len(tasks) == 1
    assert tasks[0].start == info.last_ts
    bulk.run(bulk.create_job(tasks))
    assert kite.calls[0]["from"] == "2024-06-28 15:15:00"
    after = store.read(rel, Timeframe.H1)
    assert not after.index.has_duplicates
    assert after.index.is_monotonic_increasing
    july = after[after.index >= ist(2024, 7, 1)]
    assert len(after) == len(before) + len(july)
    last = pd.Timestamp(info.last_ts)
    assert after["close"][last] == before["close"][last] + 7.0
    # A second update right away has nothing to do: the stored last bar is complete.
    info2 = store.series_info(rel.key, Timeframe.H1)
    assert info2 is not None
    assert info2.last_ts is not None
    assert build_tasks(store, [rel], Timeframe.H1, info2.last_ts, ist(2024, 7, 31, 23, 59)) == []
    assert len(store.read(rel, Timeframe.H1)) == len(after)


def test_job_resumes_after_token_expiry(
    bulk: BulkFetcher, store: ParquetStore, master: InstrumentMaster, kite: FakeKite
) -> None:
    rel = master.get(Exchange.NSE, "RELIANCE")
    tcs = master.get(Exchange.NSE, "TCS")
    # 60minute over 2 years = 2 chunks per symbol; token dies on the 3rd request (TCS chunk 1).
    tasks = build_tasks(store, [rel, tcs], Timeframe.H1, ist(2023, 1, 1), ist(2024, 12, 31))
    job = bulk.create_job(tasks)
    kite.fail_on = {3: kex.TokenException("expired", code=403)}
    with pytest.raises(TokenExpiredError):
        bulk.run(job)
    status = {j["job_id"]: j for j in bulk.jobs()}[job]
    assert status["status"] == "interrupted"
    assert status["done"] == 1
    calls_before = len(kite.calls)
    result = bulk.run(job)
    assert result.ok
    assert result.done == 2
    # Resumed: RELIANCE was not refetched; only TCS's two chunks were requested.
    resumed = kite.calls[calls_before:]
    assert [c["token"] for c in resumed] == [tcs.instrument_token] * 2
    assert len(store.read(tcs, Timeframe.H1)) == len(store.read(rel, Timeframe.H1))


def test_job_resumes_mid_task_after_last_chunk(
    bulk: BulkFetcher, store: ParquetStore, master: InstrumentMaster, kite: FakeKite
) -> None:
    rel = master.get(Exchange.NSE, "RELIANCE")
    tasks = build_tasks(store, [rel], Timeframe.M5, ist(2024, 1, 1), ist(2024, 7, 31))
    job = bulk.create_job(tasks)
    kite.fail_on = {2: kex.TokenException("expired", code=403)}
    with pytest.raises(TokenExpiredError):
        bulk.run(job)
    bulk.run(job)
    assert kite.calls[2]["from"] == "2024-04-10 00:00:00"  # chunk 2 start, not 2024-01-01
    df = store.read(rel, Timeframe.M5)
    assert not df.index.has_duplicates


def test_failed_task_does_not_stop_job(
    bulk: BulkFetcher, store: ParquetStore, master: InstrumentMaster, kite: FakeKite
) -> None:
    insts = [master.get(Exchange.NSE, s) for s in ("RELIANCE", "TCS")]
    tasks = build_tasks(store, insts, Timeframe.D1, ist(2024, 1, 1), ist(2024, 2, 1))
    job = bulk.create_job(tasks)
    kite.fail_on = {1: kex.InputException("invalid token", code=400)}
    result = bulk.run(job)
    assert result.done == 1
    assert result.failed == 1
    assert "RELIANCE" in result.errors[0]
    assert bulk.run(job).ok  # rerun retries only the failed task


def test_listing_date_not_refetched(
    bulk: BulkFetcher, store: ParquetStore, master: InstrumentMaster, kite: FakeKite
) -> None:
    rel = master.get(Exchange.NSE, "RELIANCE")
    kite.listed_from[rel.instrument_token] = date(2023, 6, 1)
    start, end = ist(2020, 1, 1), ist(2024, 1, 31)
    bulk.run(bulk.create_job(build_tasks(store, [rel], Timeframe.D1, start, end)))
    info = store.series_info(rel.key, Timeframe.D1)
    assert info is not None
    assert info.first_ts is not None
    assert info.first_ts.date() == date(2023, 6, 1)
    assert build_tasks(store, [rel], Timeframe.D1, start, end) == []


def test_continuous_futures_stored_under_alias(
    bulk: BulkFetcher, store: ParquetStore, master: InstrumentMaster, kite: FakeKite
) -> None:
    fut = master.nearest_future("NIFTY")
    assert fut.tradingsymbol == "NIFTY24NOVFUT"
    tasks = build_tasks(
        store, [fut], Timeframe.D1, ist(2024, 1, 1), ist(2024, 3, 1), continuous=True
    )
    bulk.run(bulk.create_job(tasks))
    assert kite.calls[0]["continuous"] is True
    info = store.series_info("NFO:NIFTY-CONT", Timeframe.D1)
    assert info is not None
    assert info.continuous
    assert info.rows > 30


def test_kite_data_source_plugin(kite: FakeKite, db: object, master: InstrumentMaster) -> None:
    from backtestlab.core import registry
    from backtestlab.data.db import MetaDB

    assert registry.get_data_source("kite") is KiteDataSource
    assert isinstance(db, MetaDB)
    src = KiteDataSource(kite=kite, db=db)
    assert {i.tradingsymbol for i in src.get_instruments(Exchange.NSE)} >= {"RELIANCE", "TCS"}
    assert not src.supports(Timeframe.H4)
    src.fetcher().limiter._sleep = lambda _s: None
    df = src.get_history(
        master.get(Exchange.NSE, "TCS"), Timeframe.D1, ist(2024, 1, 1), ist(2024, 1, 10)
    )
    assert "oi" not in df.columns
    assert len(df) == 8  # trading days 01-01..01-10 (the 00:00 bar on the 10th included)
