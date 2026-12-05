"""F&O in the engine: lot sizes, expiry settlement, futures rollover, option premium P&L and
the margin check. Sessions: bar 3 = 2025-01-06, bar 4 = 2025-01-07 (the first expiry)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

import pandas as pd
import pytest

from backtestlab.core.enums import Exchange, ExitReason, OptionType, Product, Segment, Side
from backtestlab.core.models import CostBreakdown, Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.backtester import Backtester, EngineConfig
from backtestlab.sdk.execution import ExecutionError
from backtestlab.sdk.testing import SYNTH
from backtestlab.tests.engine.test_backtester import ENTRY_BAR, START, bars
from backtestlab.tests.sdk.helpers import Scripted, exit_, long_

D1 = Timeframe.D1
EXP1, EXP2 = date(2025, 1, 7), date(2025, 1, 30)


def future(name: str, expiry: date, token: int) -> Instrument:
    return Instrument(
        instrument_token=token,
        tradingsymbol=name,
        exchange=Exchange.NFO,
        segment=Segment.FUTURES,
        lot_size=50,
        expiry=expiry,
        underlying="SYNTH",
    )


def call(strike: float, token: int) -> Instrument:
    return Instrument(
        instrument_token=token,
        tradingsymbol=f"SYNTH25JAN{strike:g}CE",
        exchange=Exchange.NFO,
        segment=Segment.OPTIONS,
        lot_size=50,
        expiry=EXP1,
        strike=strike,
        option_type=OptionType.CE,
        underlying="SYNTH",
    )


FUT_A, FUT_B = future("SYNTH25JAN07FUT", EXP1, 11), future("SYNTH25JAN30FUT", EXP2, 12)
CE100, CE105 = call(100, 21), call(105, 22)


def shifted(frame: pd.DataFrame, by: float) -> pd.DataFrame:
    out = frame.copy()
    for c in ("open", "high", "low", "close"):
        out[c] = out[c] + by
    return out


def premium(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    out["open"], out["high"], out["low"], out["close"] = 3.0, 4.0, 2.0, 3.5
    return out


class FakeResolver:
    def __init__(self, chain: Sequence[Instrument] = ()) -> None:
        self.chain = list(chain)

    def future(self, underlying: Instrument, on: date, which: str, roll: int) -> Instrument:
        if on <= EXP1:
            return FUT_A
        if on <= EXP2:
            return FUT_B
        raise ExecutionError("no future")

    def option_chain(self, underlying: Instrument, on: date) -> Sequence[Instrument]:
        return [c for c in self.chain if c.expiry and c.expiry >= on]


def run(strategy: Any, frame: pd.DataFrame, inst: Instrument = SYNTH, **kw: Any) -> Any:
    cfg = EngineConfig(**{"initial_capital": 100_000.0, **kw.pop("cfg", {})})
    return Backtester(cfg).run(strategy, [(inst, {D1: frame})], timeframe=D1, **kw)


def test_future_held_to_expiry_settles_at_the_close_in_lots() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    res = run(Scripted({2: long_()}), frame, FUT_A)
    (t,) = res.trades
    assert t.quantity == 50  # one lot (the default F&O sizer)
    assert t.product is Product.NRML
    assert (t.exit_time, t.exit_price, t.exit_reason) == (frame.index[4], 107.0, ExitReason.EXPIRY)
    assert t.gross_pnl == pytest.approx((107 - 102) * 50)
    # buy 5,100: brokerage min(1.53, 20) = 1.53, NSE 0.00173% 0.09, SEBI 0.01, stamp 0.10,
    # GST 18% x 1.63 = 0.2934 -> 0.29
    assert t.entry_costs == CostBreakdown(
        brokerage=1.53, exchange_txn=0.09, sebi=0.01, stamp_duty=0.10, gst=0.29
    )


def test_no_entry_into_an_expired_contract() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107), (107, 108, 106, 107), tail=2)
    res = run(Scripted({5: long_()}), frame, FUT_A)
    assert res.trades == []
    assert any("expired on 2025-01-07" in n for n in res.notes)


def test_margin_check_refuses_an_unaffordable_lot() -> None:
    # 15% of 102 x 50 = 765 margin per lot
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    poor = run(Scripted({2: long_()}), frame, FUT_A, cfg={"initial_capital": 700.0})
    assert poor.trades == []
    assert any("not enough free capital" in n for n in poor.notes)
    ok = run(Scripted({2: long_()}), frame, FUT_A, cfg={"initial_capital": 800.0})
    assert len(ok.trades) == 1
    lots = run(
        Scripted({2: long_()}),
        frame,
        FUT_A,
        cfg={"initial_capital": 100_000.0, "sizer": "pct_equity", "sizer_params": {"pct": 10}},
    )
    # 10% of 100,000 = 10,000 of margin / 15.30 per unit = 653 units -> 13 lots
    assert lots.trades[0].quantity == 650


def test_future_rollover_closes_and_reopens_at_the_roll_close() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107), (107, 108, 106, 107), (108, 109, 107, 108))
    contracts = {FUT_A.key: shifted(frame, 1.0), FUT_B.key: shifted(frame, 2.0)}
    res = run(
        Scripted({2: long_(), 6: exit_()}),
        frame,
        execution="future",
        resolver=FakeResolver(),
        bars_for=lambda inst, tf: contracts.get(inst.key),
    )
    first, second = res.trades
    assert (first.instrument, first.exit_reason) == (FUT_A.key, ExitReason.ROLLOVER)
    assert (first.entry_price, first.exit_price) == (103.0, 108.0)  # A: open 3, close 4 (+1)
    assert first.exit_time == frame.index[4]
    assert (second.instrument, second.entry_time) == (FUT_B.key, frame.index[4])
    assert second.entry_price == 109.0  # B's close on the roll day (+2)
    assert second.exit_reason is ExitReason.SIGNAL
    assert second.exit_price == 100 + 2.0  # bar 7 open (flat) on B
    assert any("rolled SYNTH25JAN07FUT -> SYNTH25JAN30FUT" in n for n in res.notes)


def test_option_bought_and_settled_in_the_money() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    res = run(
        Scripted({2: long_()}),
        frame,
        execution={"type": "option", "strike": "ATM", "expiry": "weekly"},
        resolver=FakeResolver([CE100, CE105]),
        bars_for=lambda inst, tf: premium(frame),
    )
    (t,) = res.trades
    # spot 102 at the fill: ATM is 100 (nearer than 105)
    assert t.instrument == CE100.key
    assert (t.side, t.quantity, t.entry_price) == (Side.LONG, 50, 3.0)
    # expiry close: spot 107 -> intrinsic 7
    assert (t.exit_price, t.exit_reason) == (7.0, ExitReason.EXPIRY)
    assert t.gross_pnl == pytest.approx((7 - 3) * 50)
    # settlement leg: only exercise STT 0.125% x 7 x 50 = 0.4375 -> 0.44
    exit_costs = t.costs.total - t.entry_costs.total
    assert exit_costs == pytest.approx(0.44)
    # buy premium 150: flat 20 + NSE 0.05 + SEBI 0.00 + stamp 0.00 + GST 18% x 20.05 = 3.61
    assert t.entry_costs.total == pytest.approx(20 + 0.05 + 3.61)


def test_option_expiring_worthless_has_zero_exit_price() -> None:
    frame = bars(ENTRY_BAR, (99, 100, 97, 98))
    res = run(
        Scripted({2: long_()}),
        frame,
        execution="option",
        resolver=FakeResolver([CE100, CE105]),
        bars_for=lambda inst, tf: premium(frame),
    )
    (t,) = res.trades
    assert t.exit_price == 0.0
    assert t.gross_pnl == pytest.approx(-3.0 * 50)
    assert t.costs.total == pytest.approx(t.entry_costs.total)


def test_written_option_blocks_margin_on_the_underlying() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    spec = {"type": "option", "option_side": "sell"}
    # short signal -> write a CE; 15% of spot 102 x 50 = 765 margin
    from backtestlab.tests.sdk.helpers import short_

    poor = run(
        Scripted({2: short_()}),
        frame,
        execution=spec,
        resolver=FakeResolver([CE100, CE105]),
        bars_for=lambda inst, tf: premium(frame),
        cfg={"initial_capital": 700.0},
    )
    assert poor.trades == []
    rich = run(
        Scripted({2: short_()}),
        frame,
        execution=spec,
        resolver=FakeResolver([CE100, CE105]),
        bars_for=lambda inst, tf: premium(frame),
    )
    (t,) = rich.trades
    assert t.side is Side.SHORT
    assert (t.entry_price, t.exit_price) == (3.0, 7.0)  # written at 3, settled at intrinsic 7
    assert t.gross_pnl == pytest.approx(-200.0)
    assert START  # bars start on 2025-01-01
