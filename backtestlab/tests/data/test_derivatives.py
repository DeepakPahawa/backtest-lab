from __future__ import annotations

from datetime import date

import pytest

from backtestlab.core.enums import Exchange, OptionType, Segment
from backtestlab.core.models import Instrument
from backtestlab.data.db import MetaDB
from backtestlab.data.derivatives import (
    DerivativesError,
    FuturesExpiry,
    RollPolicy,
    atm_index,
    futures_on,
    has_weekly_series,
    monthly_expiries,
    next_roll,
    parse_strike_offset,
    pick_expiry,
    pick_future,
    pick_options,
    roll_schedule,
)
from backtestlab.tests.data.universe_fixtures import MONTHLY, NIFTY_WEEKLY, ON, build_master


def fut(exp: date, sym: str = "X") -> Instrument:
    return Instrument(
        instrument_token=hash((sym, exp)) & 0xFFFFFF,
        tradingsymbol=f"{sym}{exp:%y%b}FUT".upper(),
        exchange=Exchange.NFO,
        segment=Segment.FUTURES,
        expiry=exp,
        underlying=sym,
        lot_size=50,
    )


def opt(exp: date, strike: float, t: str = "CE") -> Instrument:
    return Instrument(
        instrument_token=hash((exp, strike, t)) & 0xFFFFFF,
        tradingsymbol=f"X{exp:%y%m%d}{strike:g}{t}",
        exchange=Exchange.NFO,
        segment=Segment.OPTIONS,
        expiry=exp,
        strike=strike,
        option_type=OptionType(t),
        underlying="X",
    )


CHAIN = [fut(d) for d in MONTHLY]


def test_pick_future_near_next_far() -> None:
    assert pick_future(CHAIN, ON, "near").expiry == MONTHLY[0]
    assert pick_future(CHAIN, ON, FuturesExpiry.NEXT).expiry == MONTHLY[1]
    assert pick_future(CHAIN, ON, "far").expiry == MONTHLY[2]
    assert pick_future(CHAIN, ON, "continuous").expiry == MONTHLY[0]
    # expiry day itself still holds the expiring contract without a roll rule
    assert pick_future(CHAIN, MONTHLY[0], "near").expiry == MONTHLY[0]


def test_roll_window_counts_trading_sessions() -> None:
    # 2026-11-20 (Fri) -> 2026-11-23 (Mon expiry) is 2 sessions inclusive
    p2 = RollPolicy(days_before_expiry=2)
    assert p2.in_roll_window(MONTHLY[0], ON)
    assert pick_future(CHAIN, ON, "near", p2).expiry == MONTHLY[1]
    assert pick_future(CHAIN, ON, "next", p2).expiry == MONTHLY[2]
    with pytest.raises(DerivativesError, match="No far future"):
        pick_future(CHAIN, ON, "far", p2)
    p1 = RollPolicy(days_before_expiry=1)
    assert pick_future(CHAIN, ON, "near", p1).expiry == MONTHLY[0]
    assert next_roll(CHAIN[0], p2) == date(2026, 11, 19)
    assert next_roll(CHAIN[0], RollPolicy()) == MONTHLY[0]


def test_roll_cost() -> None:
    assert RollPolicy(cost_bps=5).roll_cost(price=50_000, quantity=30) == pytest.approx(1500)
    with pytest.raises(ValueError, match=">= 0"):
        RollPolicy(days_before_expiry=-1)


def test_roll_schedule() -> None:
    sched = roll_schedule(
        CHAIN, date(2026, 11, 16), date(2026, 12, 31), policy=RollPolicy(2, cost_bps=3)
    )
    assert [s.contract.expiry for s in sched.segments] == MONTHLY
    first, second = sched.rolls
    assert first.on == date(2026, 11, 19)
    assert first.to_contract.expiry == MONTHLY[1]
    assert second.on == date(2026, 12, 24)  # 2 sessions before 29th, skipping the 25th
    assert first.cost(100.0, 10) == pytest.approx(0.6)
    assert sched.contract_on(date(2026, 11, 20)) == CHAIN[1]
    assert sched.gaps == []
    gappy = roll_schedule(CHAIN[:1], date(2026, 11, 20), date(2026, 11, 25))
    assert gappy.gaps == [date(2026, 11, 25)]


def test_expiry_kinds() -> None:
    assert monthly_expiries(NIFTY_WEEKLY) == [date(2026, 11, 23), date(2026, 12, 29)]
    assert pick_expiry(NIFTY_WEEKLY, "weekly", 1) == date(2026, 12, 1)
    assert pick_expiry(NIFTY_WEEKLY, "monthly", 1) == date(2026, 12, 29)
    assert has_weekly_series(NIFTY_WEEKLY)
    assert not has_weekly_series(MONTHLY)
    with pytest.raises(DerivativesError):
        pick_expiry(MONTHLY, "monthly", 5)


@pytest.mark.parametrize(
    ("text", "n"), [("ATM", 0), ("atm+2", 2), ("ATM - 1", -1), (3, 3), ("-2", -2)]
)
def test_parse_strike_offset(text: str | int, n: int) -> None:
    assert parse_strike_offset(text) == n


def test_parse_strike_offset_rejects_junk() -> None:
    with pytest.raises(ValueError, match="Bad strike"):
        parse_strike_offset("OTM2")


def test_atm_index() -> None:
    ladder = [100.0, 200.0, 300.0]
    assert atm_index(ladder, 240) == 1
    assert atm_index(ladder, 260) == 2
    assert atm_index(ladder, 250) == 1  # tie -> lower
    assert atm_index(ladder, 10) == 0
    assert atm_index(ladder, 999) == 2


def test_pick_options() -> None:
    exp = MONTHLY[0]
    chain = [opt(exp, k, t) for k in (100.0, 200.0, 300.0) for t in ("CE", "PE")]
    picks, notes = pick_options(
        chain, 210, strikes=["ATM-1", "ATM", "ATM+5"], option_types=["CE", "PE"]
    )
    assert [(p.contract.strike, p.contract.option_type, p.offset) for p in picks] == [
        (100.0, OptionType.CE, -1),
        (100.0, OptionType.PE, -1),
        (200.0, OptionType.CE, 0),
        (200.0, OptionType.PE, 0),
    ]
    assert any("outside the listed strikes" in n for n in notes)
    assert any("no weekly expiries" in n for n in notes)


def test_futures_on_master_and_lot_on_trade_date(db: MetaDB) -> None:
    from backtestlab.tests.data.universe_fixtures import FakeInstrumentsKite, nfo_rows

    master = build_master(db)
    c = futures_on(master, "BANKNIFTY", ON, which="next")
    assert c.expiry == MONTHLY[1]
    assert c.lot_size == 30
    # a later master revises the lot size; trades before then keep the old one
    kite = FakeInstrumentsKite()
    new = nfo_rows(banknifty_lot=35)
    token = {i.tradingsymbol: i.instrument_token for i in master.list(Exchange.NFO)}
    for r in new:
        r["instrument_token"] = token[r["tradingsymbol"]]
    kite.rows["NFO"] = new
    master.sync(kite, [Exchange.NFO], as_of=date(2026, 12, 1))
    assert futures_on(master, "BANKNIFTY", ON, which="next").lot_size == 30
    assert futures_on(master, "BANKNIFTY", date(2026, 12, 2)).lot_size == 35
