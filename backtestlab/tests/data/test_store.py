from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backtestlab.core.bars import validate_bars
from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.market import IST
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.sources.store import StoreDataSource
from backtestlab.data.store import (
    CorporateAction,
    ParquetStore,
    back_adjust,
    load_corporate_actions,
)

REL = Instrument(
    instrument_token=738561,
    tradingsymbol="RELIANCE",
    exchange=Exchange.NSE,
    segment=Segment.EQUITY,
)
MM = Instrument(
    instrument_token=519937, tradingsymbol="M&M", exchange=Exchange.NSE, segment=Segment.EQUITY
)


def bars(start: str, n: int, freq: str = "D", base: float = 100.0) -> pd.DataFrame:
    idx = pd.date_range(start, periods=n, freq=freq, tz="Asia/Kolkata")
    close = base + np.arange(n, dtype=float)
    return pd.DataFrame(
        {"open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 10.0},
        index=idx,
    )


def close_on(df: pd.DataFrame, day: str) -> float:
    return float(df["close"].to_numpy()[df.index == pd.Timestamp(day, tz="Asia/Kolkata")][0])


def test_roundtrip_and_layout(store: ParquetStore, tmp_path: Path) -> None:
    n = store.write(REL, Timeframe.D1, bars("2024-01-01", 5))
    assert n == 5
    path = tmp_path / "candles" / "NSE" / "EQUITY" / "RELIANCE" / "1D.parquet"
    assert path.exists()
    out = store.read(REL, Timeframe.D1)
    validate_bars(out)
    assert str(pd.DatetimeIndex(out.index).tz) == "Asia/Kolkata"
    assert list(out.columns) == ["open", "high", "low", "close", "volume"]  # no oi for equity
    assert store.available_range(REL, Timeframe.D1) == (
        datetime(2024, 1, 1, tzinfo=IST),
        datetime(2024, 1, 5, tzinfo=IST),
    )


def test_overlapping_writes_deduplicate_last_wins(store: ParquetStore) -> None:
    store.write(REL, Timeframe.D1, bars("2024-01-01", 10))
    revised = bars("2024-01-08", 5, base=500.0)  # overlaps 01-08..01-10
    store.write(REL, Timeframe.D1, revised)
    out = store.read(REL, Timeframe.D1)
    assert len(out) == 12
    assert not out.index.has_duplicates
    assert out.index.is_monotonic_increasing
    assert close_on(out, "2024-01-08") == 500.0
    info = store.series_info(REL.key, Timeframe.D1)
    assert info is not None
    assert info.rows == 12


def test_duplicates_within_one_batch(store: ParquetStore) -> None:
    df = pd.concat([bars("2024-01-01", 3), bars("2024-01-02", 1, base=999.0)])
    assert store.write(REL, Timeframe.D1, df) == 3
    assert close_on(store.read(REL, Timeframe.D1), "2024-01-02") == 999.0


def test_minute_data_partitioned_by_year(store: ParquetStore, tmp_path: Path) -> None:
    df = pd.concat([bars("2023-12-29 15:28", 2, "min"), bars("2024-01-01 09:15", 3, "min")])
    store.write(REL, Timeframe.M1, df)
    d = tmp_path / "candles" / "NSE" / "EQUITY" / "RELIANCE" / "1min"
    assert sorted(p.name for p in d.iterdir()) == ["2023.parquet", "2024.parquet"]
    assert len(store.read(REL, Timeframe.M1)) == 5
    only_2024 = store.read(REL, Timeframe.M1, start=datetime(2024, 1, 1, tzinfo=IST))
    assert len(only_2024) == 3


def test_read_range_and_missing(store: ParquetStore) -> None:
    assert store.read(REL, Timeframe.H1).empty
    assert store.available_range(REL, Timeframe.H1) is None
    store.write(REL, Timeframe.D1, bars("2024-01-01", 10))
    out = store.read(
        REL, Timeframe.D1, datetime(2024, 1, 3, tzinfo=IST), datetime(2024, 1, 5, tzinfo=IST)
    )
    assert len(out) == 3


def test_symbol_with_ampersand_and_duckdb_view(store: ParquetStore) -> None:
    store.write(MM, Timeframe.D1, bars("2024-01-01", 4))
    store.write(REL, Timeframe.D1, bars("2024-01-01", 6))
    con = store.duckdb()
    rows = con.sql(
        "SELECT symbol, count(*) AS n FROM candles GROUP BY symbol ORDER BY symbol"
    ).fetchall()
    assert rows == [("M&M", 4), ("RELIANCE", 6)]


def test_store_data_source_reads_back(store: ParquetStore) -> None:
    df = bars("2024-01-01", 5)
    df.loc[df.index[2], "high"] = 1.0  # high < low: invalid
    store.write(REL, Timeframe.D1, df)
    src = StoreDataSource(store=store)
    start, end = datetime(2024, 1, 1, tzinfo=IST), datetime(2024, 12, 31, tzinfo=IST)
    out = src.get_history(REL, Timeframe.D1, start, end)
    assert len(out) == 4  # invalid bar dropped
    assert REL.key in {i.key for i in src.get_instruments()}
    strict = StoreDataSource.from_config({"on_invalid": "raise"})
    strict.store = store
    with pytest.raises(ValueError, match="high"):
        strict.get_history(REL, Timeframe.D1, start, end)


def test_back_adjust_split_and_bonus() -> None:
    df = bars("2024-01-01", 4, base=1000.0)
    split = CorporateAction("NSE", "RELIANCE", date(2024, 1, 3), "split", "1:5")
    out = back_adjust(df, [split])
    assert out["close"].tolist() == pytest.approx([200.0, 200.2, 1002.0, 1003.0])
    assert out["volume"].tolist() == [50.0, 50.0, 10.0, 10.0]
    bonus = CorporateAction("NSE", "RELIANCE", date(2024, 1, 3), "bonus", "1:1")
    assert bonus.price_factor == 0.5


def test_apply_corporate_actions_once(store: ParquetStore, tmp_path: Path) -> None:
    store.write(REL, Timeframe.D1, bars("2024-01-01", 4, base=1000.0))
    csv = tmp_path / "ca.csv"
    csv.write_text("exchange,symbol,ex_date,action,ratio\nNSE,RELIANCE,2024-01-03,bonus,1:1\n")
    actions = load_corporate_actions(csv)
    assert len(store.apply_corporate_actions(REL, Timeframe.D1, actions)) == 1
    assert store.apply_corporate_actions(REL, Timeframe.D1, actions) == []  # idempotent
    out = store.read(REL, Timeframe.D1)
    assert out["close"].tolist() == [500.0, 500.5, 1002.0, 1003.0]
    info = store.series_info(REL.key, Timeframe.D1)
    assert info is not None
    assert info.adjustment == "back_adjusted"
    assert len(info.applied_actions) == 1


def test_bad_corporate_actions_file(tmp_path: Path) -> None:
    csv = tmp_path / "ca.csv"
    csv.write_text("exchange,symbol,ex_date,action,ratio\nNSE,X,2024-01-03,dividend,1:1\n")
    with pytest.raises(ValueError, match="split or bonus"):
        load_corporate_actions(csv)


def test_files_data_source(tmp_path: Path) -> None:
    from backtestlab.core import registry

    root = tmp_path / "vendor" / "NFO" / "NIFTY23NOV19000CE"
    root.mkdir(parents=True)
    (root / "1min.csv").write_text(
        "datetime,open,high,low,close,volume,oi\n"
        "2023-11-01 09:15:00,100,105,99,104,1500,20000\n"
        "2023-11-01 09:16:00,104,106,103,105,900,20100\n"
        "2023-11-01 09:17:00,105,107,104,106,800,20200\n"
    )
    (tmp_path / "vendor" / "instruments.csv").write_text(
        "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,"
        "lot_size,instrument_type,segment,exchange\n"
        "1,1,NIFTY23NOV19000CE,NIFTY,0,2023-11-30,19000,0.05,50,CE,NFO-OPT,NFO\n"
    )
    src = registry.data_sources.create("files", {"root": str(tmp_path / "vendor")})
    (inst,) = src.get_instruments()
    assert inst.segment is Segment.OPTIONS
    df = src.get_history(
        inst,
        Timeframe.M1,
        datetime(2023, 11, 1, 9, 16, tzinfo=IST),
        datetime(2023, 11, 1, 15, 30, tzinfo=IST),
    )
    validate_bars(df)
    assert df["oi"].tolist() == [20100.0, 20200.0]
    with pytest.raises(FileNotFoundError):
        src.get_history(
            inst, Timeframe.D1, datetime(2023, 1, 1, tzinfo=IST), datetime(2024, 1, 1, tzinfo=IST)
        )
