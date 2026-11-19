"""Instrument master: daily download of ``kite.instruments()`` into the ``instruments`` table.

Each row is keyed by (exchange, tradingsymbol, instrument_token). A sync upserts every row it
sees and stamps it with ``as_of`` (the sync date); rows that disappear from Kite's dump (expired
contracts) are never deleted, so their ``as_of`` stays at the last day they were listed. The
current master for an exchange is the set of rows whose ``as_of`` equals that exchange's latest
sync date.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any, Protocol

from backtestlab.core.enums import Exchange, OptionType, Segment
from backtestlab.core.models import Instrument
from backtestlab.data.db import MetaDB
from backtestlab.data.timeutil import now_ist
from backtestlab.log import get_logger

log = get_logger(__name__)

DEFAULT_EXCHANGES: tuple[Exchange, ...] = (Exchange.NSE, Exchange.BSE, Exchange.NFO, Exchange.BFO)

_TYPE_TO_SEGMENT = {
    "EQ": Segment.EQUITY,
    "FUT": Segment.FUTURES,
    "CE": Segment.OPTIONS,
    "PE": Segment.OPTIONS,
}


class KiteInstrumentsClient(Protocol):
    def instruments(self, exchange: str | None = None) -> list[dict[str, Any]]: ...


class UnknownInstrumentError(LookupError):
    pass


def segment_for(row: Mapping[str, Any]) -> Segment | None:
    """Our segment for a Kite row, from ``instrument_type`` (indices have segment INDICES)."""
    if str(row.get("segment", "")).upper() == "INDICES":
        return Segment.INDEX
    return _TYPE_TO_SEGMENT.get(str(row.get("instrument_type", "")).upper())


def _expiry(value: Any) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def map_kite_instrument(row: Mapping[str, Any]) -> Instrument | None:
    """Map one ``kite.instruments()`` row to an :class:`Instrument`; ``None`` if unsupported
    (unknown exchange or instrument type)."""
    try:
        exchange = Exchange(str(row["exchange"]).upper())
    except ValueError:
        return None
    segment = segment_for(row)
    if segment is None:
        return None
    derivative = segment in (Segment.FUTURES, Segment.OPTIONS)
    name = str(row.get("name") or "").strip() or None
    tick = float(row.get("tick_size") or 0) or 0.05
    strike = float(row.get("strike") or 0) or None
    return Instrument(
        instrument_token=int(row["instrument_token"]),
        tradingsymbol=str(row["tradingsymbol"]),
        exchange=exchange,
        segment=segment,
        name=name,
        lot_size=max(1, int(row.get("lot_size") or 1)),
        tick_size=tick,
        expiry=_expiry(row.get("expiry")) if derivative else None,
        strike=strike if segment is Segment.OPTIONS else None,
        option_type=OptionType(str(row["instrument_type"]).upper())
        if segment is Segment.OPTIONS
        else None,
        underlying=name if derivative else None,
    )


_COLUMNS = (
    "instrument_token, exchange_token, exchange, tradingsymbol, name, kite_segment, "
    "instrument_type, segment, expiry, strike, option_type, lot_size, tick_size, underlying, "
    "first_seen, as_of"
)


class InstrumentMaster:
    def __init__(self, db: MetaDB) -> None:
        self.db = db

    # ---------------------------------------------------------------- sync

    def sync(
        self,
        kite: KiteInstrumentsClient,
        exchanges: Iterable[Exchange] = DEFAULT_EXCHANGES,
        as_of: date | None = None,
    ) -> dict[Exchange, int]:
        """Download and upsert the master for each exchange; return rows stored per exchange."""
        day = (as_of or now_ist().date()).isoformat()
        counts: dict[Exchange, int] = {}
        for exchange in exchanges:
            rows = kite.instruments(exchange.value)
            counts[exchange] = self.upsert(rows, day)
            with self.db.tx() as c:
                c.execute(
                    "INSERT OR REPLACE INTO instrument_syncs (exchange, as_of, rows, synced_at) "
                    "VALUES (?, ?, ?, ?)",
                    (exchange.value, day, counts[exchange], now_ist().isoformat()),
                )
            log.info("instruments_synced", exchange=exchange.value, rows=counts[exchange])
        return counts

    def upsert(self, rows: Iterable[Mapping[str, Any]], as_of: str) -> int:
        records = []
        for row in rows:
            inst = map_kite_instrument(row)
            if inst is None:
                continue
            records.append(
                (
                    inst.instrument_token,
                    int(row["exchange_token"]) if row.get("exchange_token") else None,
                    inst.exchange.value,
                    inst.tradingsymbol,
                    inst.name,
                    row.get("segment"),
                    row.get("instrument_type"),
                    inst.segment.value,
                    inst.expiry.isoformat() if inst.expiry else None,
                    inst.strike,
                    inst.option_type.value if inst.option_type else None,
                    inst.lot_size,
                    inst.tick_size,
                    inst.underlying,
                    as_of,
                    as_of,
                )
            )
        with self.db.tx() as c:
            c.executemany(
                f"INSERT INTO instruments ({_COLUMNS}) VALUES ({', '.join('?' * 16)}) "
                "ON CONFLICT (exchange, tradingsymbol, instrument_token) DO UPDATE SET "
                "exchange_token = excluded.exchange_token, name = excluded.name, "
                "kite_segment = excluded.kite_segment, instrument_type = excluded.instrument_type, "
                "segment = excluded.segment, expiry = excluded.expiry, strike = excluded.strike, "
                "option_type = excluded.option_type, lot_size = excluded.lot_size, "
                "tick_size = excluded.tick_size, underlying = excluded.underlying, "
                "as_of = MAX(instruments.as_of, excluded.as_of)",
                records,
            )
        return len(records)

    # ---------------------------------------------------------------- lookup

    def latest_as_of(self, exchange: Exchange) -> str | None:
        row = self.db.conn.execute(
            "SELECT MAX(as_of) AS d FROM instrument_syncs WHERE exchange = ?", (exchange.value,)
        ).fetchone()
        return row["d"] if row and row["d"] else None

    def get(self, exchange: Exchange, tradingsymbol: str, *, current: bool = True) -> Instrument:
        """Look up by symbol. ``current`` prefers the latest sync; expired contracts are still
        found (most recently listed first)."""
        rows = self.db.conn.execute(
            "SELECT * FROM instruments WHERE exchange = ? AND tradingsymbol = ? "
            "ORDER BY as_of DESC",
            (exchange.value, tradingsymbol),
        ).fetchall()
        if not rows:
            hint = (
                "" if self.latest_as_of(exchange) else " Run `backtestlab data instruments sync`."
            )
            raise UnknownInstrumentError(f"{exchange.value}:{tradingsymbol} not in master.{hint}")
        latest = self.latest_as_of(exchange)
        if current and latest and rows[0]["as_of"] != latest:
            log.warning("instrument_not_in_latest_master", key=f"{exchange}:{tradingsymbol}")
        return row_to_instrument(rows[0])

    def get_many(
        self, exchange: Exchange, symbols: Sequence[str]
    ) -> tuple[list[Instrument], list[str]]:
        found, missing = [], []
        for sym in symbols:
            try:
                found.append(self.get(exchange, sym))
            except UnknownInstrumentError:
                missing.append(sym)
        return found, missing

    def list(
        self,
        exchange: Exchange | None = None,
        *,
        segment: Segment | None = None,
        underlying: str | None = None,
        current: bool = True,
    ) -> list[Instrument]:
        sql = "SELECT i.* FROM instruments i"
        where: list[str] = []
        args: list[Any] = []
        if current:
            sql += (
                " JOIN (SELECT exchange, MAX(as_of) AS d FROM instrument_syncs GROUP BY exchange)"
                " s ON s.exchange = i.exchange AND s.d = i.as_of"
            )
        if exchange is not None:
            where.append("i.exchange = ?")
            args.append(exchange.value)
        if segment is not None:
            where.append("i.segment = ?")
            args.append(segment.value)
        if underlying is not None:
            where.append("i.underlying = ?")
            args.append(underlying)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY i.exchange, i.expiry, i.tradingsymbol"
        return [row_to_instrument(r) for r in self.db.conn.execute(sql, args).fetchall()]

    def nearest_future(self, underlying: str, exchange: Exchange = Exchange.NFO) -> Instrument:
        """The nearest-expiry current future on ``underlying`` (for continuous data)."""
        futures = self.list(exchange, segment=Segment.FUTURES, underlying=underlying)
        if not futures:
            raise UnknownInstrumentError(f"No current {exchange.value} future on {underlying}")
        return min(futures, key=lambda i: i.expiry or date.max)


def row_to_instrument(row: Mapping[str, Any]) -> Instrument:
    return Instrument(
        instrument_token=int(row["instrument_token"]),
        tradingsymbol=row["tradingsymbol"],
        exchange=Exchange(row["exchange"]),
        segment=Segment(row["segment"]),
        name=row["name"],
        lot_size=int(row["lot_size"]),
        tick_size=float(row["tick_size"]),
        expiry=date.fromisoformat(row["expiry"]) if row["expiry"] else None,
        strike=row["strike"],
        option_type=OptionType(row["option_type"]) if row["option_type"] else None,
        underlying=row["underlying"],
    )
