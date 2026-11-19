"""A small but realistic NSE/NFO instrument master (Kite row format) for universe tests.

Resolve date is 2026-11-20. Monthly F&O expiries: 2026-11-23 (24th is a holiday), 2026-12-29,
2027-01-25. BANKNIFTY options are monthly only (as on NSE since Nov 2024); NIFTY options also
have weekly expiries. YESBANK and UNIONBANK have no F&O here.
"""

from __future__ import annotations

from datetime import date
from itertools import count
from typing import Any

import pandas as pd

from backtestlab.core.enums import Exchange
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.instruments import InstrumentMaster
from backtestlab.data.store import ParquetStore

ON = date(2026, 11, 20)
SYNC = date(2026, 11, 20)
MONTHLY = [date(2026, 11, 23), date(2026, 12, 29), date(2027, 1, 25)]
NIFTY_WEEKLY = [
    date(2026, 11, 23),
    date(2026, 12, 1),
    date(2026, 12, 8),
    date(2026, 12, 15),
    date(2026, 12, 22),
    date(2026, 12, 29),
]

BANKS = [
    "AUBANK",
    "AXISBANK",
    "BANKBARODA",
    "CANBK",
    "FEDERALBNK",
    "HDFCBANK",
    "ICICIBANK",
    "IDFCFIRSTB",
    "INDUSINDBK",
    "KOTAKBANK",
    "PNB",
    "SBIN",
    "UNIONBANK",
    "YESBANK",
]
NO_FNO = {"UNIONBANK", "YESBANK"}
IT = [
    "COFORGE",
    "HCLTECH",
    "INFY",
    "LTM",
    "MPHASIS",
    "OFSS",
    "PERSISTENT",
    "TCS",
    "TECHM",
    "WIPRO",
    "KPITTECH",
    "TATAELXSI",
]
AUTO = ["MARUTI", "M&M", "EICHERMOT", "BAJAJ-AUTO"]

_tokens = count(1_000_000)


def _row(**kw: Any) -> dict[str, Any]:
    base = {
        "instrument_token": next(_tokens),
        "exchange_token": "1",
        "last_price": 0.0,
        "expiry": "",
        "strike": 0.0,
        "tick_size": 0.05,
        "lot_size": 1,
        "instrument_type": "EQ",
    }
    return base | kw


def nse_rows() -> list[dict[str, Any]]:
    rows = [_row(tradingsymbol=s, name=s, segment="NSE", exchange="NSE") for s in BANKS + IT + AUTO]
    for name in ("NIFTY BANK", "NIFTY 50", "NIFTY IT"):
        rows.append(
            _row(tradingsymbol=name, name=name, segment="INDICES", exchange="NSE", lot_size=0)
        )
    return rows


def _mon(d: date) -> str:
    return f"{d:%y}{d.strftime('%b').upper()}"


def nfo_rows(banknifty_lot: int = 30) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sym in [b for b in BANKS if b not in NO_FNO] + ["BANKNIFTY", "NIFTY"]:
        lot = banknifty_lot if sym == "BANKNIFTY" else 75 if sym == "NIFTY" else 500
        for exp in MONTHLY:
            rows.append(
                _row(
                    tradingsymbol=f"{sym}{_mon(exp)}FUT",
                    name=sym,
                    expiry=exp,
                    lot_size=lot,
                    instrument_type="FUT",
                    segment="NFO-FUT",
                    exchange="NFO",
                )
            )
    # BANKNIFTY monthly options, strikes 50000..54000 step 100
    for exp in MONTHLY[:2]:
        for k in range(50000, 54001, 100):
            for t in ("CE", "PE"):
                rows.append(
                    _row(
                        tradingsymbol=f"BANKNIFTY{_mon(exp)}{k}{t}",
                        name="BANKNIFTY",
                        expiry=exp,
                        strike=float(k),
                        lot_size=banknifty_lot,
                        instrument_type=t,
                        segment="NFO-OPT",
                        exchange="NFO",
                    )
                )
    # NIFTY weekly options, strikes 25500..26500 step 50
    for exp in NIFTY_WEEKLY:
        for k in range(25500, 26501, 50):
            for t in ("CE", "PE"):
                rows.append(
                    _row(
                        tradingsymbol=f"NIFTY{exp:%y%m%d}{k}{t}",
                        name="NIFTY",
                        expiry=exp,
                        strike=float(k),
                        lot_size=75,
                        instrument_type=t,
                        segment="NFO-OPT",
                        exchange="NFO",
                    )
                )
    return rows


class FakeInstrumentsKite:
    def __init__(self) -> None:
        self.rows = {"NSE": nse_rows(), "NFO": nfo_rows()}

    def instruments(self, exchange: str | None = None) -> list[dict[str, Any]]:
        return self.rows[exchange or "NSE"]


def build_master(db: MetaDB) -> InstrumentMaster:
    m = InstrumentMaster(db)
    m.sync(FakeInstrumentsKite(), [Exchange.NSE, Exchange.NFO], as_of=SYNC)
    return m


def write_daily(
    store: ParquetStore,
    inst: Instrument,
    close: float,
    volume: float,
    end: date = ON,
    n: int = 30,
) -> None:
    idx = pd.bdate_range(end=pd.Timestamp(end), periods=n, tz="Asia/Kolkata")
    df = pd.DataFrame(
        {"open": close, "high": close, "low": close, "close": close, "volume": volume}, index=idx
    )
    df.index.name = "timestamp"
    store.write(inst, Timeframe.D1, df, source="test")
