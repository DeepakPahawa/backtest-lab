"""An API client over a small stored dataset: four IT stocks with synthetic 1H + 1D bars."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.instruments import InstrumentMaster
from backtestlab.data.store import ParquetStore
from backtestlab.sdk.testing import synthetic_h1
from backtestlab.settings import get_settings
from backtestlab.tests.mtf_fixtures import daily_from_h1

IT_SYMBOLS = {"TCS": 21, "INFY": 22, "HCLTECH": 23, "WIPRO": 24}


class _FakeKite:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def instruments(self, exchange: str | None = None) -> list[dict[str, Any]]:
        return self.rows


class Api:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def wait(self, job: dict[str, Any], timeout: float = 120.0) -> dict[str, Any]:
        end = time.time() + timeout
        while time.time() < end:
            state = self.client.get(f"/jobs/{job['id']}").json()
            if state["status"] in ("DONE", "FAILED", "INTERRUPTED"):
                return state  # type: ignore[no-any-return]
            time.sleep(0.1)
        raise AssertionError(f"job {job['id']} did not finish: {state}")


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    monkeypatch.setenv("API_JOB_MODE", "thread")
    monkeypatch.delenv("RESULTS_DATABASE_URL", raising=False)
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    s = get_settings()
    db = MetaDB(s.database_path)
    store = ParquetStore(s.candles_dir, db)
    rows = []
    for sym, seed in IT_SYMBOLS.items():
        inst = Instrument(
            instrument_token=seed,
            tradingsymbol=sym,
            exchange=Exchange.NSE,
            segment=Segment.EQUITY,
        )
        h1 = synthetic_h1(
            date(2022, 1, 3),
            date(2024, 6, 28),
            seed=seed,
            base=1500.0,
            cycle_bars=120,
            cycle_amp=0.08,
        )
        store.write(inst, Timeframe.H1, h1)
        store.write(inst, Timeframe.D1, daily_from_h1(h1))
        rows.append(
            {
                "instrument_token": seed,
                "exchange_token": str(seed),
                "tradingsymbol": sym,
                "name": sym,
                "last_price": 0.0,
                "expiry": "",
                "strike": 0.0,
                "tick_size": 0.05,
                "lot_size": 1,
                "instrument_type": "EQ",
                "segment": "NSE",
                "exchange": "NSE",
            }
        )
    InstrumentMaster(db).sync(_FakeKite(rows), [Exchange.NSE], as_of=date(2022, 1, 1))
    from backtestlab.api.app import create_app

    with TestClient(create_app()) as client:
        yield Api(client)
    get_settings.cache_clear()
