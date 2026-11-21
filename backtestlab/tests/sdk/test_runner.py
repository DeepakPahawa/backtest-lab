"""The strategy runner: fill timing, stops/targets, exit rules, reversals, hooks, equity."""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backtestlab.core.enums import ExitReason, Side
from backtestlab.core.exits import (
    AtrStop,
    EndOfDayExit,
    FixedStop,
    FixedTarget,
    IndicatorExit,
    RiskRewardTarget,
    TimeExit,
    TrailingStop,
)
from backtestlab.core.interfaces import PatternRequirement, StrategyContext
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.runner import RunError, RunResult, run_strategy, session_last
from backtestlab.sdk.testing import SYNTH, frames_from_h1, synthetic_h1
from backtestlab.tests.sdk.helpers import Scripted, daily, exit_, flat, long_, short_

D1 = Timeframe.D1


def run(strategy: Scripted, bars: pd.DataFrame, **kw: Any) -> RunResult:
    return run_strategy(strategy, SYNTH, {D1: bars}, timeframe=D1, initial_capital=10_000, **kw)


def test_signal_fills_at_next_open_and_exits_at_next_open() -> None:
    bars = daily(
        [
            (100, 101, 99, 100),
            (100, 101, 99, 100),
            (100, 101, 99, 100),
            (105, 106, 104, 105),
            (106, 108, 105, 107),
            (110, 111, 109, 110),
        ]
    )
    s = Scripted({2: long_(), 3: exit_()})
    res = run(s, bars)
    (t,) = res.trades
    assert t.entry_time == bars.index[3]
    assert t.entry_price == 105
    assert t.exit_time == bars.index[4]
    assert t.exit_price == 106
    assert t.exit_reason is ExitReason.SIGNAL
    assert t.quantity == 10_000 // 105
    assert t.side is Side.LONG
    assert s.closed == [t]


def test_stop_fills_at_level_or_at_the_gap_open() -> None:
    bars = daily([*flat(3), (100, 101, 94, 96), *flat(2)])
    res = run(Scripted({1: long_(stop_loss=95.0)}), bars)
    (t,) = res.trades
    assert (t.exit_price, t.exit_reason, t.exit_time) == (95.0, ExitReason.STOP_LOSS, bars.index[3])

    gap = daily([*flat(3), (90, 92, 89, 91), *flat(2)])
    (t,) = run(Scripted({1: long_(stop_loss=95.0)}), gap).trades
    assert t.exit_price == 90.0  # gapped through the stop: filled at the open


def test_stop_wins_when_stop_and_target_share_a_bar() -> None:
    bars = daily([*flat(3), (100, 112, 90, 100), *flat(2)])
    (t,) = run(Scripted({1: long_(stop_loss=95.0, target=110.0)}), bars).trades
    assert t.exit_reason is ExitReason.STOP_LOSS


def test_target_and_rr_rules() -> None:
    bars = daily([*flat(3), (100, 109, 99, 108), (108, 111, 107, 110), *flat(2, 110)])
    s = Scripted({1: long_()}, rules=[FixedStop(points=5), RiskRewardTarget(2.0)])
    (t,) = run(s, bars).trades
    assert t.exit_reason is ExitReason.TAKE_PROFIT
    assert t.exit_price == 110.0  # entry 100 + 2 * 5
    # a level carried by the signal wins over the rule
    (t2,) = run(Scripted({1: long_(target=105.0)}, rules=[FixedTarget(pct=50)]), bars).trades
    assert t2.exit_price == 105.0


def test_short_side_levels() -> None:
    bars = daily([*flat(3), (100, 101, 93, 94), *flat(2, 94)])
    s = Scripted({1: short_()}, rules=[FixedStop(pct=5), FixedTarget(pct=5)])
    (t,) = run(s, bars).trades
    assert (t.side, t.exit_reason, t.exit_price) == (Side.SHORT, ExitReason.TAKE_PROFIT, 95.0)
    assert t.gross_pnl == pytest.approx(5 * t.quantity)


def test_trailing_stop_ratchets_and_reports_its_reason() -> None:
    bars = daily(
        [
            *flat(2),
            (100, 101, 99, 100),
            (100, 111, 100, 110),
            (110, 121, 110, 120),
            (120, 120, 105, 106),
            *flat(2, 106),
        ]
    )
    s = Scripted({1: long_()}, rules=[TrailingStop(points=10)])
    (t,) = run(s, bars).trades
    assert t.exit_reason is ExitReason.TRAILING_STOP
    assert t.exit_price == 111.0  # best high 121 - 10, never loosened


def test_time_exit_after_n_bars() -> None:
    bars = daily(flat(12))
    (t,) = run(Scripted({1: long_()}, rules=[TimeExit(3)]), bars).trades
    assert t.exit_reason is ExitReason.TIME_EXIT
    assert t.entry_time == bars.index[2]
    assert t.exit_time == bars.index[5]
    assert t.bars_held == 3


def test_indicator_exit_and_atr_stop_requirement() -> None:
    bars = daily([(100 + i, 101 + i, 99 + i, 100 + i) for i in range(30)])
    rule = IndicatorExit(lambda ctx, pos: ctx.close >= 120, "close >= 120")
    s = Scripted({16: long_()}, rules=[AtrStop(2.0, length=5), rule])
    res = run(s, bars)
    (t,) = res.trades
    assert t.exit_reason is ExitReason.SIGNAL
    assert t.tag == "close >= 120"
    assert t.exit_time == bars.index[21]  # decided at the close of bar 20, filled at 21's open
    assert s.seen[18]["open"].stop_loss == pytest.approx(117 - 2 * 2.0)  # ATR(5) = 2


def test_reverse_and_same_direction_entries() -> None:
    bars = daily(flat(10))
    s = Scripted({1: long_(), 2: long_(), 4: short_()})
    res = run(s, bars)
    first, second = res.trades
    assert (first.side, first.exit_reason, first.exit_time) == (
        Side.LONG,
        ExitReason.SIGNAL,
        bars.index[5],
    )
    assert first.tag.startswith("reverse")
    assert (second.side, second.entry_time) == (Side.SHORT, bars.index[5])
    assert second.exit_reason is ExitReason.END_OF_DATA
    assert len(res.signals) == 3


def test_context_position_equity_and_history() -> None:
    bars = daily([(100 + i, 101 + i, 99 + i, 100 + i) for i in range(8)])
    hist: list[pd.DataFrame] = []
    s = Scripted({1: long_()}, on_bar=lambda ctx: hist.append(ctx.history(3)))
    res = run(s, bars)
    assert s.seen[1]["position"] == 0
    assert s.seen[3]["position"] > 0
    qty = res.trades[0].quantity
    # bar 3 close 103, entry 102 at bar 2 open
    assert s.seen[3]["equity"] == pytest.approx(10_000 + qty * (103 - 102))
    assert len(hist[0]) == 1
    assert len(hist[5]) == 3
    assert hist[5].index[-1] == bars.index[5]
    total = sum(t.net_pnl for t in res.trades)
    assert res.equity.iloc[-1] == pytest.approx(10_000 + total)


def test_start_skips_trading_but_warms_up() -> None:
    bars = daily(flat(10))
    s = Scripted({1: long_(), 6: long_()})
    res = run(s, bars, start=bars.index[5].to_pydatetime())
    assert [t.entry_time for t in res.trades] == [bars.index[7]]
    assert res.bars == 5


def test_end_of_day_exit_intraday() -> None:
    h1 = synthetic_h1(date(2024, 1, 1), date(2024, 3, 29), seed=4)
    frames = frames_from_h1(h1, [Timeframe.H1])
    bars = frames[Timeframe.H1]
    script = {i: long_() for i in range(10, len(bars) - 1, 9)}
    s = Scripted(script, rules=[EndOfDayExit()], tf=Timeframe.H1)
    res = run_strategy(s, SYNTH, frames)
    assert res.trades
    last = session_last(bars)
    for t in res.trades:
        assert t.entry_time.date() == t.exit_time.date()
        assert t.exit_reason is ExitReason.END_OF_DAY
        i = bars.index.get_loc(t.exit_time)
        assert last[i]
        assert t.exit_price == bars["close"].iloc[i]


def test_pattern_events_become_visible_only_after_their_bar_closes() -> None:
    frames = frames_from_h1(
        synthetic_h1(seed=9, cycle_bars=200, cycle_amp=0.12), [Timeframe.H4, Timeframe.D1]
    )
    d1 = frames[Timeframe.D1]
    seen: list[tuple[Any, list[Any]]] = []

    class Watcher(Scripted):
        def required_timeframes(self) -> tuple[Timeframe, ...]:
            return (Timeframe.D1,)

        def required_patterns(self) -> tuple[PatternRequirement, ...]:
            return (
                PatternRequirement("support_resistance", timeframe=Timeframe.D1),
                PatternRequirement("bullish_engulfing"),
            )

    def look(ctx: StrategyContext) -> None:
        end = ctx.bar.bar_end
        for ev in ctx.patterns(timeframe=Timeframe.D1):
            assert pd.Timestamp(d1["bar_end"].loc[pd.Timestamp(ev.timestamp)]) <= end
        for ev in ctx.patterns("bullish_engulfing"):
            assert ev.timestamp <= ctx.bar.timestamp
        seen.append((ctx.bar.timestamp, ctx.patterns(within=0)))

    s = Watcher({}, tf=Timeframe.H4, on_bar=look)
    run_strategy(s, SYNTH, frames)
    assert any(evs for _, evs in seen), "expected some pattern events"


def test_prepare_must_keep_the_index() -> None:
    class Bad(Scripted):
        def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
            return bars.iloc[1:]

    with pytest.raises(RunError, match="index unchanged"):
        run(Bad({}), daily(flat(5)))


def test_conflicting_indicator_columns_are_rejected() -> None:
    from backtestlab.core.interfaces import IndicatorRequirement

    class Clash(Scripted):
        def required_indicators(self):  # type: ignore[no-untyped-def]
            return (IndicatorRequirement("atr", {"length": 3}, alias="_atr_14"),)

    with pytest.raises(RunError, match="different settings"):
        run(Clash({}, rules=[AtrStop()]), daily(flat(5)))


def test_session_last() -> None:
    idx = pd.DatetimeIndex(
        ["2024-01-01 09:15", "2024-01-01 15:15", "2024-01-02 09:15"], tz="Asia/Kolkata"
    )
    assert session_last(pd.DataFrame(index=idx)).tolist() == [False, True, True]
    assert np.asarray(session_last(pd.DataFrame(index=idx[:0]))).size == 0
