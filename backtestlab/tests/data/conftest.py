from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from backtestlab.core.enums import Exchange
from backtestlab.data.db import MetaDB
from backtestlab.data.instruments import InstrumentMaster
from backtestlab.data.kite_fetcher import BulkFetcher, KiteFetcher
from backtestlab.data.ratelimit import Backoff, TokenBucket
from backtestlab.data.store import ParquetStore
from backtestlab.tests.data.fakes import FakeKite


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[MetaDB]:
    d = MetaDB(tmp_path / "meta.db")
    yield d
    d.close()


@pytest.fixture
def store(tmp_path: Path, db: MetaDB) -> ParquetStore:
    return ParquetStore(tmp_path / "candles", db)


@pytest.fixture
def kite() -> FakeKite:
    return FakeKite()


@pytest.fixture
def master(db: MetaDB, kite: FakeKite) -> InstrumentMaster:
    m = InstrumentMaster(db)
    m.sync(kite, [Exchange.NSE, Exchange.NFO], as_of=date(2024, 11, 20))
    return m


@pytest.fixture
def fetcher(kite: FakeKite, db: MetaDB, clock: FakeClock) -> KiteFetcher:
    return KiteFetcher.from_db(
        kite,
        db,
        limiter=TokenBucket(3.0, clock=clock, sleep=clock.sleep),
        backoff=Backoff(retries=3, base=0.5, jitter=0.0),
        sleep=clock.sleep,
    )


@pytest.fixture
def bulk(fetcher: KiteFetcher, store: ParquetStore, db: MetaDB) -> BulkFetcher:
    return BulkFetcher(fetcher, store, db)
