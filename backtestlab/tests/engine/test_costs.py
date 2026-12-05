"""Zerodha charges, recomputed by hand from the published rates (see zerodha_charges.yaml)."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from backtestlab.core import registry
from backtestlab.core.bars import BarRow
from backtestlab.core.enums import Exchange, OptionType, OrderSide, Product, Segment
from backtestlab.core.market import IST
from backtestlab.core.models import CostBreakdown, Fill, Instrument
from backtestlab.engine.costs.zerodha import ChargesError, load_schedule, parse_schedule

TCS = Instrument(
    instrument_token=2953217, tradingsymbol="TCS", exchange=Exchange.NSE, segment=Segment.EQUITY
)
FUT = Instrument(
    instrument_token=9,
    tradingsymbol="TCS25JANFUT",
    exchange=Exchange.NFO,
    segment=Segment.FUTURES,
    lot_size=175,
    expiry=date(2025, 1, 30),
    underlying="TCS",
)
OPT = Instrument(
    instrument_token=10,
    tradingsymbol="NIFTY25JAN24000CE",
    exchange=Exchange.NFO,
    segment=Segment.OPTIONS,
    lot_size=50,
    expiry=date(2025, 1, 30),
    strike=24000,
    option_type=OptionType.CE,
    underlying="NIFTY",
)


def fill(side: OrderSide, qty: int, price: float, on: date = date(2025, 1, 6)) -> Fill:
    return Fill(
        order_id="x",
        timestamp=datetime(on.year, on.month, on.day, 9, 15, tzinfo=IST),
        instrument="x",
        side=side,
        quantity=qty,
        price=price,
    )


def zerodha(**params: object):  # type: ignore[no-untyped-def]
    return registry.cost_models.create("zerodha", params)


def test_equity_delivery_buy_and_sell() -> None:
    z = zerodha()
    # buy 100 @ 1000 = 1,00,000: STT 0.1% 100.00, NSE 0.00297% 2.97, SEBI 10/cr 0.10,
    # stamp 0.015% 15.00, GST 18% x (0 + 2.97 + 0.10) = 0.5526 -> 0.55
    buy = z.costs(fill(OrderSide.BUY, 100, 1000.0), TCS, is_entry=True, product=Product.CNC)
    assert buy == CostBreakdown(stt=100.0, exchange_txn=2.97, sebi=0.10, stamp_duty=15.0, gst=0.55)
    assert buy.total == pytest.approx(118.62)
    # sell 100 @ 1100 = 1,10,000: STT 110.00, NSE 3.267 -> 3.27, SEBI 0.11, DP 13.00,
    # GST 18% x (3.27 + 0.11 + 13) = 2.9484 -> 2.95
    sell = z.costs(fill(OrderSide.SELL, 100, 1100.0), TCS, is_entry=False, product=Product.CNC)
    assert sell == CostBreakdown(stt=110.0, exchange_txn=3.27, sebi=0.11, gst=2.95, dp_charges=13.0)
    assert sell.total == pytest.approx(129.33)


def test_equity_intraday_brokerage_is_capped() -> None:
    z = zerodha()
    # 0.03% of 1,00,000 = 30 > cap 20; no STT on the buy; stamp 0.003% = 3.00
    buy = z.costs(fill(OrderSide.BUY, 100, 1000.0), TCS, is_entry=True, product=Product.MIS)
    assert buy == CostBreakdown(
        brokerage=20.0, exchange_txn=2.97, sebi=0.10, stamp_duty=3.0, gst=4.15
    )
    # small order: 0.03% of 10,200 = 3.06 (under the cap); STT 0.025% on the sell
    sell = z.costs(fill(OrderSide.SELL, 100, 102.0), TCS, is_entry=True, product=Product.MIS)
    assert sell.brokerage == 3.06
    assert sell.stt == 2.55
    assert sell.dp_charges == 0.0


def test_futures_and_options_profiles() -> None:
    z = zerodha()
    # futures buy 1,50,000 x 2 = 3,00,000: brokerage min(90, 20) = 20, NSE 0.00173% 5.19,
    # SEBI 0.30, stamp 0.002% 6.00, GST 18% x 25.49 = 4.5882 -> 4.59
    fb = z.costs(fill(OrderSide.BUY, 150, 2000.0), FUT, is_entry=True)
    assert fb == CostBreakdown(
        brokerage=20.0, exchange_txn=5.19, sebi=0.30, stamp_duty=6.0, gst=4.59
    )
    # option sell premium 50 x 200 = 10,000: flat 20, STT 0.1% 10.00, NSE 0.03503% 3.50,
    # SEBI 0.01, GST 18% x 23.51 = 4.2318 -> 4.23
    os_ = z.costs(fill(OrderSide.SELL, 50, 200.0), OPT, is_entry=False)
    assert os_ == CostBreakdown(brokerage=20.0, stt=10.0, exchange_txn=3.50, sebi=0.01, gst=4.23)


def test_rates_follow_the_trade_date() -> None:
    z = zerodha()
    old = z.costs(fill(OrderSide.BUY, 100, 1000.0, date(2024, 6, 3)), TCS, is_entry=True)
    assert old.exchange_txn == 3.22  # 0.00322% before 1 Oct 2024
    fut_2025 = z.costs(fill(OrderSide.SELL, 150, 2000.0, date(2025, 6, 2)), FUT, is_entry=False)
    fut_2026 = z.costs(fill(OrderSide.SELL, 150, 2000.0, date(2026, 6, 1)), FUT, is_entry=False)
    assert fut_2025.stt == 60.0  # 0.02%
    assert fut_2026.stt == 150.0  # 0.05% from 1 Apr 2026


def test_settlement_leg_only_pays_exercise_stt() -> None:
    z = zerodha()
    # long ITM call settled at intrinsic 300 x 50 = 15,000: STT 0.125% = 18.75, nothing else
    c = z.costs(fill(OrderSide.SELL, 50, 300.0), OPT, is_entry=False, settlement=True)
    assert c == CostBreakdown(stt=18.75)
    assert z.costs(fill(OrderSide.BUY, 50, 300.0), OPT, is_entry=False, settlement=True).total == 0


def test_forced_profile_and_no_costs_model() -> None:
    z = zerodha(profile="eq_intraday")
    c = z.costs(fill(OrderSide.BUY, 100, 1000.0), TCS, is_entry=True, product=Product.CNC)
    assert c.brokerage == 20.0
    none = registry.cost_models.create("none")
    assert none.costs(fill(OrderSide.BUY, 100, 1000.0), TCS, is_entry=True).total == 0


def test_charges_file_override(tmp_path: Path) -> None:
    text = (Path(__file__).parents[2] / "engine/config/zerodha_charges.yaml").read_text()
    custom = tmp_path / "charges.yaml"
    custom.write_text(text.replace("dp_per_sell: 13.0", "dp_per_sell: 20.0"))
    z = zerodha(charges_file=str(custom))
    sell = z.costs(fill(OrderSide.SELL, 1, 1000.0), TCS, is_entry=False, product=Product.CNC)
    assert sell.dp_charges == 20.0


def test_schedule_validation() -> None:
    with pytest.raises(ChargesError, match="non-empty"):
        parse_schedule({})
    with pytest.raises(ChargesError, match="undefined"):
        parse_schedule({"versions": [{"from": "2020-01-01", "profiles": {"futures": {}}}]})
    sched = load_schedule()
    assert sched.version_on(date(2025, 1, 1)).effective == date(2024, 10, 1)


def test_slippage_models() -> None:
    bar = BarRow(datetime(2025, 1, 6, tzinfo=IST), 100, 101, 99, 100, 0)
    ticks = registry.slippage_models.create("ticks", {"ticks": 2})
    assert ticks.apply(100.0, OrderSide.BUY, 1, bar, TCS) == pytest.approx(100.10)
    assert ticks.apply(100.0, OrderSide.SELL, 1, bar, TCS) == pytest.approx(99.90)
    pct = registry.slippage_models.create("pct", {"pct": 0.1})
    assert pct.apply(1000.0, OrderSide.BUY, 1, bar, TCS) == pytest.approx(1001.0)
    atr = registry.slippage_models.create("atr", {"fraction": 0.1, "length": 14})
    assert atr.needs_atr == 14
    assert atr.apply(100.0, OrderSide.SELL, 1, bar, TCS, atr=5.0) == pytest.approx(99.5)
    assert atr.apply(100.0, OrderSide.SELL, 1, bar, TCS, atr=None) == 100.0
