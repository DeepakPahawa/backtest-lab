"""The backtest engine on tiny hand-made datasets: every number below is worked out by hand.

Bars are D1 sessions from 2025-01-01 (so the 1 Oct 2024 Zerodha rates apply). ``FLAT`` bars
are (100, 101, 99, 100). The scripted strategy signals at the close of bar 2 unless noted,
so a ``next_open`` entry fills at bar 3's open.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

import pandas as pd
import pytest

from backtestlab.core.enums import ExitReason, OrderType, Product, Side
from backtestlab.core.exits import FixedStop, FixedTarget, NextOpenExit
from backtestlab.core.interfaces import NoParams, Strategy, StrategyContext
from backtestlab.core.models import CostBreakdown, Instrument, Signal
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.backtester import Backtester, BacktestResult, EngineConfig, intrabar_exit
from backtestlab.sdk.testing import SYNTH
from backtestlab.tests.sdk.helpers import Bar, Scripted, daily, exit_, flat, long_, short_

D1 = Timeframe.D1
START = date(2025, 1, 1)
ENTRY_BAR: Bar = (102, 104, 101, 103)


def bars(*extra: Bar, lead: int = 3, tail: int = 2) -> pd.DataFrame:
    return daily([*flat(lead), *extra, *flat(tail)], start=START)


def run(
    strategy: Strategy[Any],
    frame: pd.DataFrame,
    *,
    tf: Timeframe = D1,
    inst: Instrument = SYNTH,
    **cfg: Any,
) -> BacktestResult:
    cfg.setdefault("initial_capital", 100_000.0)
    return Backtester(EngineConfig(**cfg)).run(strategy, [(inst, {tf: frame})], timeframe=tf)


QTY100: dict[str, Any] = {"sizer": "fixed_qty", "sizer_params": {"qty": 100}}


# --------------------------------------------------------------------------- fills and costs


def test_next_open_fills_and_delivery_costs_by_hand() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107), (107, 108, 106, 107))
    res = run(Scripted({2: long_(), 3: exit_()}), frame, **QTY100)
    (t,) = res.trades
    assert (t.entry_time, t.entry_price) == (frame.index[3], 102.0)
    assert (t.exit_time, t.exit_price) == (frame.index[4], 105.0)
    assert t.product is Product.CNC
    # buy 100 @ 102 = 10,200: STT 10.20, NSE 0.30294 -> 0.30, SEBI 0.01, stamp 1.53,
    # GST 18% x 0.31 = 0.0558 -> 0.06                                   = 12.10
    assert t.entry_costs == CostBreakdown(
        stt=10.20, exchange_txn=0.30, sebi=0.01, stamp_duty=1.53, gst=0.06
    )
    # sell 100 @ 105 = 10,500: STT 10.50, NSE 0.31, SEBI 0.01, DP 13.00,
    # GST 18% x 13.32 = 2.3976 -> 2.40                                  = 26.22
    assert t.costs.total == pytest.approx(12.10 + 26.22)
    assert t.gross_pnl == pytest.approx(300.0)
    assert t.net_pnl == pytest.approx(300.0 - 38.32)
    assert res.equity.iloc[-1] == pytest.approx(100_000 + 261.68)
    # bar 3 close: cash 100,000 - 12.10, plus (103 - 102) x 100 unrealised
    assert res.equity.loc[frame.index[3]] == pytest.approx(100_087.90)


def test_same_close_fill_model() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    res = run(Scripted({2: long_(), 3: exit_()}), frame, fill_model="same_close", **QTY100)
    (t,) = res.trades
    assert (t.entry_time, t.entry_price) == (frame.index[2], 100.0)
    assert (t.exit_time, t.exit_price) == (frame.index[3], 103.0)


def test_next_open_exit_buys_the_close_and_sells_the_next_open() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    res = run(Scripted({2: long_()}, [NextOpenExit()]), frame, fill_model="same_close", **QTY100)
    (t,) = res.trades
    assert (t.entry_time, t.entry_price) == (frame.index[2], 100.0)
    assert (t.exit_time, t.exit_price) == (frame.index[3], 102.0)
    assert t.exit_reason is ExitReason.TIME_EXIT


def test_next_open_exit_with_next_open_fills_holds_one_bar() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    res = run(Scripted({2: long_()}, [NextOpenExit()]), frame, **QTY100)
    (t,) = res.trades
    assert (t.entry_time, t.entry_price) == (frame.index[3], 102.0)
    assert (t.exit_time, t.exit_price) == (frame.index[4], 105.0)


def test_pct_equity_sizing_leaves_room_for_charges() -> None:
    # 100,000 / 102 = 980 shares, but 980 x 102 + 118.57 charges > 100,000; 979 fits
    # (99,858 + 118.46 = 99,976.46)
    res = run(Scripted({2: long_(), 3: exit_()}), bars(ENTRY_BAR, (105, 108, 104, 107)))
    assert res.trades[0].quantity == 979
    assert res.trades[0].entry_costs.total == pytest.approx(118.46)


def test_fixed_risk_and_per_symbol_cap() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    rules = [FixedStop(points=2)]
    risk = run(
        Scripted({2: long_(), 3: exit_()}, rules),
        frame,
        sizer="fixed_risk",
        sizer_params={"risk_pct": 1.0},
    )
    assert risk.trades[0].quantity == 500  # 1% of 100,000 / (102 - 100)
    capped = run(Scripted({2: long_(), 3: exit_()}), frame, per_symbol_cap_pct=25)
    assert capped.trades[0].quantity == 245  # 25,000 / 102


def test_slippage_is_a_cost_not_a_price() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    res = run(
        Scripted({2: long_(), 3: exit_()}),
        frame,
        slippage_model="ticks",
        slippage_params={"ticks": 2},
        **QTY100,
    )
    (t,) = res.trades
    assert (t.entry_price, t.exit_price) == (102.0, 105.0)
    # 2 ticks x 0.05 x 100 shares, each leg
    assert t.entry_costs.slippage == pytest.approx(10.0)
    assert t.costs.slippage == pytest.approx(20.0)
    # charges are on the slipped prices: buy 100 @ 102.10 -> STT 10.21
    assert t.entry_costs.stt == pytest.approx(10.21)


# --------------------------------------------------------------------------- stops / targets

BRACKET = [FixedStop(points=2), FixedTarget(points=4)]  # entry 102: stop 100, target 106


@pytest.mark.parametrize(
    ("bar", "rule", "price", "reason"),
    [
        ((104, 107, 99, 104), "stop_first", 100.0, ExitReason.STOP_LOSS),
        ((104, 107, 99, 104), "target_first", 106.0, ExitReason.TAKE_PROFIT),
        ((104, 107, 99, 104), "nearest_open", 106.0, ExitReason.TAKE_PROFIT),
        ((101, 107, 99, 104), "nearest_open", 100.0, ExitReason.STOP_LOSS),
        ((98, 99, 97, 98), "stop_first", 98.0, ExitReason.STOP_LOSS),  # gap through the stop
        ((107, 108, 106, 107), "stop_first", 107.0, ExitReason.TAKE_PROFIT),  # gap through target
        ((103, 104, 102, 103), "stop_first", 100.0, ExitReason.END_OF_DATA),
    ],
)
def test_stops_targets_and_the_intrabar_rule(
    bar: Bar, rule: str, price: float, reason: ExitReason
) -> None:
    frame = bars((102, 103, 101, 102), bar, tail=0)
    res = run(Scripted({2: long_()}, BRACKET), frame, intrabar=rule, **QTY100)
    (t,) = res.trades
    assert t.exit_reason is reason
    if reason is ExitReason.END_OF_DATA:
        assert t.exit_price == frame["close"].iloc[-1]
    else:
        assert t.exit_price == price
        assert t.exit_time == frame.index[4]


def test_intrabar_rule_for_shorts() -> None:
    from backtestlab.core.models import Position
    from backtestlab.tests.engine.test_builtin_plugins import T0

    p = Position(
        instrument="x",
        side=Side.SHORT,
        quantity=1,
        entry_time=T0,
        entry_price=100,
        stop_loss=102,
        target=96,
    )
    assert intrabar_exit(p, 100, 103, 95, "stop_first") == (102, ExitReason.STOP_LOSS)
    assert intrabar_exit(p, 100, 103, 95, "target_first") == (96, ExitReason.TAKE_PROFIT)
    assert intrabar_exit(p, 101.5, 103, 95, "nearest_open") == (102, ExitReason.STOP_LOSS)
    assert intrabar_exit(p, 95, 96, 94, "stop_first") == (95, ExitReason.TAKE_PROFIT)


# --------------------------------------------------------------------------- limit / stop entries


def test_limit_entry_fills_when_touched() -> None:
    res = run(Scripted({2: long_(limit=101.0)}), bars(ENTRY_BAR), **QTY100)
    assert res.trades[0].entry_price == 101.0
    assert res.signals[0].order_type is OrderType.LIMIT


def test_limit_entry_expires_untouched() -> None:
    res = run(Scripted({2: long_(limit=100.5)}), bars(ENTRY_BAR, (103, 104, 100, 101)), **QTY100)
    assert res.trades == []  # day order: only bar 3 could fill it


def test_limit_entry_works_for_valid_bars() -> None:
    frame = bars(ENTRY_BAR, (103, 104, 100, 101))
    res = run(Scripted({2: long_(limit=100.5, valid_bars=2)}), frame, **QTY100)
    (t,) = res.trades
    assert (t.entry_time, t.entry_price) == (frame.index[4], 100.5)


def test_stop_entry_and_gap_through_it() -> None:
    res = run(Scripted({2: long_(stop_entry=103.5)}), bars(ENTRY_BAR), **QTY100)
    assert res.trades[0].entry_price == 103.5
    gap = run(Scripted({2: long_(stop_entry=103.5)}), bars((104, 105, 103, 104)), **QTY100)
    assert gap.trades[0].entry_price == 104.0


# --------------------------------------------------------------------------- shorts and products


def test_equity_short_is_intraday_and_squared_off_at_the_close() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    res = run(Scripted({2: short_()}), frame, **QTY100)
    (t,) = res.trades
    assert t.side is Side.SHORT
    assert t.product is Product.MIS
    assert (t.entry_time, t.entry_price) == (frame.index[3], 102.0)
    assert (t.exit_time, t.exit_price, t.exit_reason) == (
        frame.index[3],
        103.0,
        ExitReason.END_OF_DAY,
    )
    # sell 10,200 MIS: brokerage 3.06, STT 0.025% 2.55, NSE 0.30, SEBI 0.01, GST 0.61 = 6.53
    # buy  10,300 MIS: brokerage 3.09, NSE 0.31, SEBI 0.01, stamp 0.31, GST 0.61     = 4.33
    assert t.entry_costs.total == pytest.approx(6.53)
    assert t.costs.total == pytest.approx(10.86)
    assert t.net_pnl == pytest.approx(-110.86)


def test_short_rules_never_overnight_and_weekly() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    never = run(Scripted({2: short_()}), frame, equity_shorts="never", **QTY100)
    assert never.trades == []
    assert any("equity_shorts=never" in n for n in never.notes)
    weekly = run(Scripted({2: short_()}), frame, tf=Timeframe.W1, **QTY100)
    assert weekly.trades == []
    assert any("cannot be shorted overnight" in n for n in weekly.notes)
    overnight = run(Scripted({2: short_(), 4: exit_()}), frame, equity_shorts="overnight", **QTY100)
    (t,) = overnight.trades
    assert t.exit_reason is ExitReason.SIGNAL
    assert t.product is Product.CNC


def test_same_day_long_round_trip_is_charged_as_intraday() -> None:
    frame = bars((102, 104, 99, 103))  # stop at 100 is hit on the entry bar
    res = run(Scripted({2: long_()}, [FixedStop(points=2)]), frame, **QTY100)
    (t,) = res.trades
    assert t.product is Product.MIS
    # buy 10,200 MIS: 3.06 + NSE 0.30 + SEBI 0.01 + stamp 0.31 + GST 0.61 = 4.29
    # sell 10,000 MIS: 3.00 + STT 2.50 + NSE 0.30 + SEBI 0.01 + GST 0.60 = 6.41
    assert t.entry_costs.total == pytest.approx(4.29)
    assert t.costs.total == pytest.approx(10.70)
    assert res.equity.iloc[-1] == pytest.approx(100_000 - 200 - 10.70)


def test_intraday_product_squares_off_longs() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    res = run(Scripted({2: long_()}), frame, equity_product="intraday", **QTY100)
    (t,) = res.trades
    assert (t.exit_reason, t.exit_price, t.product) == (ExitReason.END_OF_DAY, 103.0, Product.MIS)


def test_reversal_closes_then_opens() -> None:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107), (107, 108, 106, 107))
    res = run(Scripted({2: long_(), 3: short_()}), frame, equity_shorts="overnight", **QTY100)
    long_t, short_t = res.trades
    assert long_t.exit_time == short_t.entry_time == frame.index[4]
    assert short_t.side is Side.SHORT


# --------------------------------------------------------------------------- portfolio


class RankedLong(Strategy[NoParams]):
    """Every symbol signals long at bar 2 with a per-symbol strength."""

    STRENGTH: dict[str, float] = {"A": 0.9, "B": 0.1, "C": 0.5}  # noqa: RUF012

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if ctx.bar.i == 2:
            return [ctx.enter_long("rank", strength=self.STRENGTH[ctx.instrument.tradingsymbol])]
        return []


def _sym(name: str, token: int) -> Instrument:
    return SYNTH.model_copy(update={"tradingsymbol": name, "instrument_token": token})


def _universe() -> list[tuple[Instrument, dict[Timeframe, pd.DataFrame]]]:
    frame = bars(ENTRY_BAR, (105, 108, 104, 107))
    return [(_sym(s, k), {D1: frame}) for k, s in enumerate("ABC", start=1)]


def test_portfolio_ranks_entries_into_free_slots_with_shared_capital() -> None:
    cfg = EngineConfig(
        initial_capital=100_000,
        mode="portfolio",
        max_positions=2,
        sizer="pct_equity",
        sizer_params={"pct": 50},
    )
    res = Backtester(cfg).run(RankedLong(), _universe(), timeframe=D1)
    got = {t.instrument: t.quantity for t in res.trades}
    # A (0.9) then C (0.5); B (0.1) finds no slot
    assert set(got) == {"NSE:A", "NSE:C"}
    # A: 50% of 100,000 / 102 = 490. C: free = 100,000 - 59.29 - 49,980 = 49,960.71, so
    # 490 x 102 + charges no longer fits; 489 x 102 + 59.17 = 49,937.17 does
    assert got == {"NSE:A": 490, "NSE:C": 489}
    assert any("NSE:B entry skipped: no free portfolio slot" in n for n in res.notes)


def test_portfolio_rank_by_column() -> None:
    data = []
    for inst, frames in _universe():
        f = frames[D1].copy()
        f["volume"] = {"A": 1.0, "B": 3.0, "C": 2.0}[inst.tradingsymbol]
        data.append((inst, {D1: f}))
    cfg = EngineConfig(mode="portfolio", max_positions=1, rank_by="volume")
    res = Backtester(cfg).run(RankedLong(), data, timeframe=D1)
    assert [t.instrument for t in res.trades] == ["NSE:B"]
    asc = Backtester(cfg.model_copy(update={"rank_ascending": True})).run(
        RankedLong(), data, timeframe=D1
    )
    assert [t.instrument for t in asc.trades] == ["NSE:A"]


def test_isolated_mode_gives_each_symbol_its_own_capital() -> None:
    res = Backtester(EngineConfig(initial_capital=100_000)).run(
        RankedLong(), _universe(), timeframe=D1
    )
    assert res.mode == "isolated"
    assert sorted(res.per_symbol) == ["NSE:A", "NSE:B", "NSE:C"]
    assert {t.quantity for t in res.trades} == {979}
    assert res.initial_capital == 300_000
    assert res.equity.iloc[0] == pytest.approx(300_000)


def test_symbol_without_bars_in_the_window_is_skipped_not_crashed() -> None:
    """An isolated run on an empty frame (a stock listed after the window) gives no trades."""
    from backtestlab.core import registry

    strategy = registry.strategies.create("any_rsi_divergence", {})  # needs ATR, RSI
    frame = bars().iloc[:0]
    res = Backtester(EngineConfig(initial_capital=100_000.0)).run(
        strategy, [(SYNTH, {D1: frame}), (SYNTH, {D1: bars()})], timeframe=D1
    )
    assert res.trades == []
