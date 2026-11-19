from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from backtestlab.core import registry
from backtestlab.core.bars import BarRow, BarView
from backtestlab.core.enums import (
    Exchange,
    ExitReason,
    OrderSide,
    Segment,
    Side,
    SignalAction,
    TradeOutcome,
)
from backtestlab.core.interfaces import StrategyContext
from backtestlab.core.market import IST
from backtestlab.core.models import CostBreakdown, Instrument, Signal, Trade
from backtestlab.core.timeframe import Timeframe
from backtestlab.tests.conftest import make_bars

T0 = datetime(2024, 1, 1, 9, 15, tzinfo=IST)
T1 = datetime(2024, 1, 1, 10, 15, tzinfo=IST)
TCS = Instrument(
    instrument_token=2953217, tradingsymbol="TCS", exchange=Exchange.NSE, segment=Segment.EQUITY
)


def trade(exit_price: float, reason: ExitReason = ExitReason.SIGNAL, costs: float = 0) -> Trade:
    return Trade(
        trade_id="t",
        instrument="NSE:TCS",
        segment=Segment.EQUITY,
        timeframe=Timeframe.D1,
        strategy="x",
        side=Side.LONG,
        quantity=10,
        entry_time=T0,
        entry_price=100,
        exit_time=T1,
        exit_price=exit_price,
        costs=CostBreakdown(brokerage=costs),
        exit_reason=reason,
        bars_held=1,
    )


class TestOutcomeClassifiers:
    def test_net_pnl_counts_costs(self) -> None:
        c = registry.outcome_classifiers.create("net_pnl")
        assert c.classify(trade(101)) is TradeOutcome.SUCCESS
        assert c.classify(trade(101, costs=15)) is TradeOutcome.FAILURE  # +10 gross, -5 net
        assert c.classify(trade(100)) is TradeOutcome.BREAKEVEN

    def test_net_pnl_band(self) -> None:
        c = registry.outcome_classifiers.create("net_pnl", {"breakeven_band": 50})
        assert c.classify(trade(104)) is TradeOutcome.BREAKEVEN
        assert c.classify(trade(106)) is TradeOutcome.SUCCESS
        assert c.apply(trade(94)).outcome is TradeOutcome.FAILURE

    def test_return_pct(self) -> None:
        c = registry.outcome_classifiers.create("return_pct", {"success_pct": 2, "failure_pct": 1})
        assert c.classify(trade(103)) is TradeOutcome.SUCCESS
        assert c.classify(trade(101.5)) is TradeOutcome.BREAKEVEN
        assert c.classify(trade(98.5)) is TradeOutcome.FAILURE

    def test_exit_reason(self) -> None:
        c = registry.outcome_classifiers.create("exit_reason")
        assert c.classify(trade(99, ExitReason.TAKE_PROFIT)) is TradeOutcome.SUCCESS
        assert c.classify(trade(101, ExitReason.STOP_LOSS)) is TradeOutcome.FAILURE
        assert c.classify(trade(101, ExitReason.END_OF_DAY)) is TradeOutcome.SUCCESS

    def test_exit_reason_overlap_rejected(self) -> None:
        with pytest.raises(ValidationError, match="overlap"):
            registry.outcome_classifiers.create(
                "exit_reason", {"success_reasons": ["STOP_LOSS"], "failure_reasons": ["STOP_LOSS"]}
            )


def test_slippage_moves_against_trade() -> None:
    bar = BarRow(timestamp=T0, open=100, high=101, low=99, close=100, volume=1)
    none = registry.slippage_models.create("none")
    assert none.apply(100, OrderSide.BUY, 1, bar, TCS) == 100
    bps = registry.slippage_models.create("fixed_bps", {"bps": 10})
    assert bps.apply(100, OrderSide.BUY, 1, bar, TCS) == pytest.approx(100.1)
    assert bps.apply(100, OrderSide.SELL, 1, bar, TCS) == pytest.approx(99.9)


def test_buy_and_hold_enters_once() -> None:

    s = registry.strategies.create("buy_and_hold")
    bars = make_bars(3)
    ctx = StrategyContext(instrument=TCS, timeframe=Timeframe.M15)
    s.on_init(ctx)
    signals: list[Signal] = []
    for i in range(len(bars)):
        ctx.view = BarView(bars, i)
        signals += s.on_bar(ctx)
    assert [x.action for x in signals] == [SignalAction.ENTER_LONG]
    assert signals[0].instrument == "NSE:TCS"
