"""Hand-built bar frames and a scripted strategy for runner tests."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time
from typing import Any

import pandas as pd

from backtestlab.core.exits import ExitRule
from backtestlab.core.interfaces import NoParams, Strategy, StrategyContext
from backtestlab.core.market import IST
from backtestlab.core.models import Signal, Trade
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import load_calendar

Bar = tuple[float, float, float, float]  # open, high, low, close


def daily(bars: Sequence[Bar], start: date = date(2024, 1, 1)) -> pd.DataFrame:
    """D1 bars (with bar_start / bar_end) on consecutive NSE sessions."""
    days = load_calendar().sessions(start, date(2026, 12, 31))[: len(bars)]
    idx = pd.DatetimeIndex([datetime.combine(d, time(0, 0), tzinfo=IST) for d in days]).as_unit(
        "ns"
    )
    df = pd.DataFrame(list(bars), columns=["open", "high", "low", "close"], index=idx)
    df["volume"] = 1000.0
    df["bar_start"] = idx
    df["bar_end"] = pd.DatetimeIndex(
        [datetime.combine(d, time(15, 30), tzinfo=IST) for d in days]
    ).as_unit("ns")
    df.attrs = {"instrument": "NSE:SYNTH", "timeframe": "1D"}
    return df


def flat(n: int, price: float = 100.0) -> list[Bar]:
    return [(price, price + 1, price - 1, price)] * n


Script = Mapping[int, Callable[[StrategyContext], Signal]]


class Scripted(Strategy[NoParams]):
    """Emits the scripted signal at bar i; records what it saw."""

    def __init__(
        self,
        script: Script,
        rules: Sequence[ExitRule] = (),
        tf: Timeframe | None = None,
        **hooks: Any,
    ) -> None:
        super().__init__()
        self.script, self.rules, self.tf, self.hooks = script, tuple(rules), tf, hooks
        self.closed: list[Trade] = []
        self.seen: list[dict[str, Any]] = []

    def primary_timeframe(self) -> Timeframe | None:
        return self.tf

    def exits(self) -> tuple[ExitRule, ...]:
        return self.rules

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        self.seen.append(
            {
                "i": ctx.bar.i,
                "position": ctx.position,
                "equity": ctx.equity,
                "open": ctx.open_position,
            }
        )
        if "on_bar" in self.hooks:
            self.hooks["on_bar"](ctx)
        fn = self.script.get(ctx.bar.i)
        return [fn(ctx)] if fn else []

    def on_trade_closed(self, ctx: StrategyContext, trade: Trade) -> None:
        self.closed.append(trade)


def long_(**kw: Any) -> Callable[[StrategyContext], Signal]:
    return lambda ctx: ctx.enter_long("test", **kw)


def short_(**kw: Any) -> Callable[[StrategyContext], Signal]:
    return lambda ctx: ctx.enter_short("test", **kw)


def exit_() -> Callable[[StrategyContext], Signal]:
    return lambda ctx: ctx.exit("test exit")
