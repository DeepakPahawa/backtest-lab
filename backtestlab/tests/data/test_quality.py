from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar, load_calendar
from backtestlab.data.db import MetaDB
from backtestlab.data.quality import check_series, save_report

REL = Instrument(
    instrument_token=1, tradingsymbol="RELIANCE", exchange=Exchange.NSE, segment=Segment.EQUITY
)
CAL = TradingCalendar([date(2024, 1, 26)], [date(2024, 1, 20)])  # Republic Day; a Saturday


def frame(index: list[str] | pd.DatetimeIndex, close: float | list[float] = 100.0) -> pd.DataFrame:
    idx = pd.DatetimeIndex(index)
    idx = idx.tz_localize("Asia/Kolkata") if idx.tz is None else idx
    c = np.broadcast_to(np.asarray(close, dtype=float), (len(idx),)).copy()
    return pd.DataFrame(
        {"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1.0}, index=idx
    )


def checks(df: pd.DataFrame, tf: Timeframe = Timeframe.D1) -> dict[str, int]:
    return {i.check: i.count for i in check_series(df, REL, tf, CAL)}


def trading_days(start: str, end: str) -> list[str]:
    return [d.isoformat() for d in CAL.sessions(date.fromisoformat(start), date.fromisoformat(end))]


def test_clean_series() -> None:
    assert checks(frame(trading_days("2024-01-01", "2024-01-31"))) == {}


def test_missing_session_and_holiday() -> None:
    days = [d for d in trading_days("2024-01-01", "2024-01-31") if d != "2024-01-10"]
    issues = check_series(frame(days), REL, Timeframe.D1, CAL)
    assert [(i.check, i.count, i.sample) for i in issues] == [
        ("missing_sessions", 1, ("2024-01-10",))
    ]
    # Bars on the holiday or a normal Sunday are unexpected; the special Saturday is fine.
    extra = frame(
        sorted(
            [*trading_days("2024-01-01", "2024-01-31"), "2024-01-26", "2024-01-21", "2024-01-20"]
        )
    )
    assert checks(extra) == {"unexpected_sessions": 2}


def test_bad_prices() -> None:
    df = frame(trading_days("2024-01-01", "2024-01-05"))
    df.loc[df.index[0], "close"] = 0.0
    df.loc[df.index[1], "high"] = 50.0  # high < low
    df.loc[df.index[2], "open"] = 200.0  # open above high
    out = checks(df)
    assert out["non_positive_price"] == 1
    assert out["high_below_low"] == 1
    assert out["ohlc_inconsistent"] >= 2
    assert out["price_jump"] >= 1  # 100 -> 0 -> 100


def test_duplicates() -> None:
    days = trading_days("2024-01-01", "2024-01-05")
    assert checks(frame([*days[:3], days[2], *days[3:]]))["duplicate_bars"] == 1


def test_intraday_gaps_and_outside_session() -> None:
    days = ["2024-01-01", "2024-01-02", "2024-01-03"]
    stamps: list[pd.Timestamp] = []
    for d in days:
        stamps += list(pd.date_range(f"{d} 09:15", f"{d} 15:15", freq="60min"))
    # Middle day loses two bars; first/last days may be partial and are not flagged.
    stamps = [
        s
        for s in stamps
        if s not in (pd.Timestamp("2024-01-02 11:15"), pd.Timestamp("2024-01-02 12:15"))
    ]
    stamps.append(pd.Timestamp("2024-01-03 15:30"))
    out = checks(frame(pd.DatetimeIndex(sorted(stamps))), Timeframe.H1)
    assert out == {"intraday_gaps": 2, "outside_session": 1}


def test_price_jump_only_for_equities() -> None:
    df = frame(trading_days("2024-01-01", "2024-01-05"), close=[100, 100, 20, 20, 20])
    assert checks(df) == {"price_jump": 1}
    opt = Instrument(
        instrument_token=2,
        tradingsymbol="X24JAN100CE",
        exchange=Exchange.NFO,
        segment=Segment.OPTIONS,
        expiry=date(2024, 1, 25),
        strike=100,
        option_type="CE",
    )
    assert check_series(df, opt, Timeframe.D1, CAL) == []


def test_report_saved(db: MetaDB) -> None:
    days = [d for d in trading_days("2024-01-01", "2024-01-31") if d != "2024-01-10"]
    run_id = save_report(db, check_series(frame(days), REL, Timeframe.D1, CAL))
    row = db.conn.execute("SELECT * FROM data_quality WHERE run_id = ?", (run_id,)).fetchone()
    assert row["check_name"] == "missing_sessions"
    assert row["key"] == "NSE:RELIANCE"


def test_bundled_calendar() -> None:
    cal = load_calendar()
    assert not cal.is_trading_day(date(2024, 1, 22))  # special holiday
    assert cal.is_trading_day(date(2024, 1, 20))  # special Saturday session
    assert not cal.is_trading_day(date(2024, 1, 21))  # Sunday
    assert cal.is_trading_day(date(2024, 1, 23))
    assert cal.covers(date(2020, 6, 1))
