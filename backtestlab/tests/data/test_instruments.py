from __future__ import annotations

from datetime import date

import pytest

from backtestlab.core.enums import Exchange, OptionType, Segment
from backtestlab.data.db import MetaDB
from backtestlab.data.instruments import (
    InstrumentMaster,
    UnknownInstrumentError,
    map_kite_instrument,
)
from backtestlab.tests.data.fakes import EQ_ROWS, NFO_ROWS, FakeKite


def test_map_equity_index_future_option() -> None:
    eq = map_kite_instrument(EQ_ROWS[0])
    assert eq is not None
    assert (eq.segment, eq.expiry, eq.strike, eq.underlying) == (Segment.EQUITY, None, None, None)
    idx = map_kite_instrument(EQ_ROWS[2])
    assert idx is not None
    assert idx.segment is Segment.INDEX
    assert idx.tick_size == 0.05  # Kite reports 0 for indices
    assert idx.lot_size == 1
    fut = map_kite_instrument(NFO_ROWS[0])
    assert fut is not None
    assert (fut.segment, fut.expiry, fut.underlying) == (
        Segment.FUTURES,
        date(2024, 12, 26),
        "NIFTY",
    )
    ce = map_kite_instrument(NFO_ROWS[2])
    assert ce is not None
    assert (ce.segment, ce.strike, ce.option_type, ce.lot_size) == (
        Segment.OPTIONS,
        24000.0,
        OptionType.CE,
        25,
    )


def test_map_string_expiry_and_unknown_rows() -> None:
    row = {**NFO_ROWS[0], "expiry": "2024-12-26"}
    inst = map_kite_instrument(row)
    assert inst is not None
    assert inst.expiry == date(2024, 12, 26)
    assert map_kite_instrument({**EQ_ROWS[0], "exchange": "MCX"}) is None
    assert map_kite_instrument({**EQ_ROWS[0], "instrument_type": "XYZ"}) is None


def test_sync_keeps_expired_contracts(db: MetaDB) -> None:
    kite = FakeKite()
    master = InstrumentMaster(db)
    master.sync(kite, [Exchange.NFO], as_of=date(2024, 11, 20))
    # Next month: November contracts are gone from Kite's dump.
    kite.rows["NFO"] = [NFO_ROWS[0]]
    master.sync(kite, [Exchange.NFO], as_of=date(2024, 12, 2))
    current = master.list(Exchange.NFO)
    assert [i.tradingsymbol for i in current] == ["NIFTY24DECFUT"]
    everything = master.list(Exchange.NFO, current=False)
    assert len(everything) == 4
    expired = master.get(Exchange.NFO, "NIFTY24NOV24000CE", current=False)
    assert expired.expiry == date(2024, 11, 28)
    rows = db.conn.execute(
        "SELECT tradingsymbol, first_seen, as_of FROM instruments ORDER BY tradingsymbol"
    ).fetchall()
    as_of = {r["tradingsymbol"]: (r["first_seen"], r["as_of"]) for r in rows}
    assert as_of["NIFTY24DECFUT"] == ("2024-11-20", "2024-12-02")
    assert as_of["NIFTY24NOVFUT"] == ("2024-11-20", "2024-11-20")


def test_resync_same_day_is_idempotent(db: MetaDB) -> None:
    kite = FakeKite()
    master = InstrumentMaster(db)
    master.sync(kite, [Exchange.NSE], as_of=date(2024, 11, 20))
    master.sync(kite, [Exchange.NSE], as_of=date(2024, 11, 20))
    assert db.conn.execute("SELECT COUNT(*) FROM instruments").fetchone()[0] == 3


def test_lookup_helpers(master: InstrumentMaster) -> None:
    found, missing = master.get_many(Exchange.NSE, ["RELIANCE", "NOPE"])
    assert [i.tradingsymbol for i in found] == ["RELIANCE"]
    assert missing == ["NOPE"]
    with pytest.raises(UnknownInstrumentError):
        master.get(Exchange.NSE, "NOPE")
    assert master.nearest_future("NIFTY").tradingsymbol == "NIFTY24NOVFUT"
    opts = master.list(Exchange.NFO, segment=Segment.OPTIONS, underlying="NIFTY")
    assert {o.option_type for o in opts} == {OptionType.CE, OptionType.PE}
    with pytest.raises(UnknownInstrumentError):
        master.nearest_future("BANKNIFTY")
