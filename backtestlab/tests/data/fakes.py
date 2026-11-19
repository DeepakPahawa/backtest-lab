"""A fake ``KiteConnect`` that serves deterministic candles and enforces Kite's range limits."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Any

from kiteconnect import exceptions as kex

from backtestlab.core.market import IST
from backtestlab.data.calendar import load_calendar
from backtestlab.data.db import DEFAULT_INTERVAL_LIMITS

INTERVAL_MINUTES = {
    "minute": 1,
    "3minute": 3,
    "5minute": 5,
    "10minute": 10,
    "15minute": 15,
    "30minute": 30,
    "60minute": 60,
}

EQ_ROWS: list[dict[str, Any]] = [
    {
        "instrument_token": 738561,
        "exchange_token": "2885",
        "tradingsymbol": "RELIANCE",
        "name": "RELIANCE INDUSTRIES",
        "last_price": 0.0,
        "expiry": "",
        "strike": 0.0,
        "tick_size": 0.05,
        "lot_size": 1,
        "instrument_type": "EQ",
        "segment": "NSE",
        "exchange": "NSE",
    },
    {
        "instrument_token": 2953217,
        "exchange_token": "11536",
        "tradingsymbol": "TCS",
        "name": "TATA CONSULTANCY SERV LT",
        "last_price": 0.0,
        "expiry": "",
        "strike": 0.0,
        "tick_size": 0.05,
        "lot_size": 1,
        "instrument_type": "EQ",
        "segment": "NSE",
        "exchange": "NSE",
    },
    {
        "instrument_token": 256265,
        "exchange_token": "1001",
        "tradingsymbol": "NIFTY 50",
        "name": "NIFTY 50",
        "last_price": 0.0,
        "expiry": "",
        "strike": 0.0,
        "tick_size": 0.0,
        "lot_size": 0,
        "instrument_type": "EQ",
        "segment": "INDICES",
        "exchange": "NSE",
    },
]

NFO_ROWS: list[dict[str, Any]] = [
    {
        "instrument_token": 9000001,
        "exchange_token": "1",
        "tradingsymbol": "NIFTY24DECFUT",
        "name": "NIFTY",
        "last_price": 0.0,
        "expiry": date(2024, 12, 26),
        "strike": 0.0,
        "tick_size": 0.05,
        "lot_size": 25,
        "instrument_type": "FUT",
        "segment": "NFO-FUT",
        "exchange": "NFO",
    },
    {
        "instrument_token": 9000002,
        "exchange_token": "2",
        "tradingsymbol": "NIFTY24NOVFUT",
        "name": "NIFTY",
        "last_price": 0.0,
        "expiry": date(2024, 11, 28),
        "strike": 0.0,
        "tick_size": 0.05,
        "lot_size": 25,
        "instrument_type": "FUT",
        "segment": "NFO-FUT",
        "exchange": "NFO",
    },
    {
        "instrument_token": 9000003,
        "exchange_token": "3",
        "tradingsymbol": "NIFTY24NOV24000CE",
        "name": "NIFTY",
        "last_price": 0.0,
        "expiry": date(2024, 11, 28),
        "strike": 24000.0,
        "tick_size": 0.05,
        "lot_size": 25,
        "instrument_type": "CE",
        "segment": "NFO-OPT",
        "exchange": "NFO",
    },
    {
        "instrument_token": 9000004,
        "exchange_token": "4",
        "tradingsymbol": "NIFTY24NOV24000PE",
        "name": "NIFTY",
        "last_price": 0.0,
        "expiry": date(2024, 11, 28),
        "strike": 24000.0,
        "tick_size": 0.05,
        "lot_size": 25,
        "instrument_type": "PE",
        "segment": "NFO-OPT",
        "exchange": "NFO",
    },
]


def _parse(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=IST)
    return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)


class FakeKite:
    """Serves one bar per trading day (day) or per slot 09:15-15:30 (intraday).

    ``fail_on`` maps a 1-based call number to an exception raised on that call. ``listed_from``
    makes a token return no data before that date (like a recent IPO).
    """

    def __init__(
        self,
        *,
        access_token: str | None = None,
        api_key: str = "key",
        rows: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.api_key = api_key
        self.access_token = access_token
        self.rows = rows if rows is not None else {"NSE": EQ_ROWS, "NFO": NFO_ROWS}
        self.calls: list[dict[str, Any]] = []
        self.fail_on: dict[int, Exception | Callable[[], Exception]] = {}
        self.listed_from: dict[int, date] = {}
        self.price_bump = 0.0
        self.calendar = load_calendar()

    # -- auth
    def login_url(self) -> str:
        return f"https://kite.zerodha.com/connect/login?api_key={self.api_key}&v=3"

    def generate_session(self, request_token: str, api_secret: str) -> dict[str, Any]:
        if request_token == "bad":
            raise kex.TokenException("Token is invalid or has expired.", code=403)
        return {"access_token": f"at-{request_token}", "user_id": "AB1234"}

    def profile(self) -> dict[str, Any]:
        return {"user_name": "Test"}

    # -- data
    def instruments(self, exchange: str | None = None) -> list[dict[str, Any]]:
        if exchange is None:
            return [r for rows in self.rows.values() for r in rows]
        return list(self.rows.get(exchange, []))

    def historical_data(
        self,
        instrument_token: int,
        from_date: Any,
        to_date: Any,
        interval: str,
        continuous: bool = False,
        oi: bool = False,
    ) -> list[dict[str, Any]]:
        self.calls.append(
            {
                "token": instrument_token,
                "from": from_date,
                "to": to_date,
                "interval": interval,
                "continuous": continuous,
                "oi": oi,
            }
        )
        n = len(self.calls)
        if n in self.fail_on:
            exc = self.fail_on.pop(n)
            raise exc() if callable(exc) else exc
        start, end = _parse(from_date), _parse(to_date)
        if end < start:
            raise kex.InputException("Invalid `to` date", code=400)
        limit = DEFAULT_INTERVAL_LIMITS[interval]
        if (end - start) > timedelta(days=limit):
            raise kex.InputException("interval exceeds max limit", code=400)
        listed = self.listed_from.get(instrument_token)
        out = []
        for ts in self._timestamps(start, end, interval):
            if listed and ts.date() < listed:
                continue
            base = 100.0 + (ts.toordinal() % 50) + ts.hour / 10 + self.price_bump
            rec = {
                "date": ts,
                "open": base,
                "high": base + 2,
                "low": base - 2,
                "close": base + 1,
                "volume": 1000 + ts.day,
            }
            if oi:
                rec["oi"] = 5000
            out.append(rec)
        return out

    def _timestamps(self, start: datetime, end: datetime, interval: str) -> list[datetime]:
        out = []
        d = start.date()
        while d <= end.date():
            if self.calendar.is_trading_day(d):
                if interval == "day":
                    stamps = [datetime.combine(d, time(0, 0), tzinfo=IST)]
                else:
                    m = INTERVAL_MINUTES[interval]
                    first = datetime.combine(d, time(9, 15), tzinfo=IST)
                    close = datetime.combine(d, time(15, 30), tzinfo=IST)
                    stamps = []
                    t = first
                    while t < close:
                        stamps.append(t)
                        t += timedelta(minutes=m)
                out += [t for t in stamps if start <= t <= end]
            d += timedelta(days=1)
        return out
