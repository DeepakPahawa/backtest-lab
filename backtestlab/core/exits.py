"""Built-in exit rules a strategy declares in ``Strategy.exits()``; the engine applies them.

    def exits(self):
        return (AtrStop(2.0), RiskRewardTarget(2.0), TrailingStop(atr=3.0), TimeExit(20),
                IndicatorExit(lambda ctx, pos: ctx.indicator("rsi") > 70, "rsi overbought"),
                EndOfDayExit())

How the engine uses them, per position:

* :meth:`ExitRule.initial` once at entry sets the stop / target (a level the entry signal
  already carries wins; rules only fill in what is missing). Stops run before targets, so a
  :class:`RiskRewardTarget` sees the stop.
* Every later bar the engine first checks the stop / target against the bar's range (a gap
  through the level fills at the open; if both are touched in one bar the stop wins).
* At the bar's close :meth:`ExitRule.update` may tighten the stop (trailing) and
  :meth:`ExitRule.check` may exit: on the next bar's open, or at this bar's close for
  :class:`EndOfDayExit`.

All levels are on the *signal series* (the bars the strategy runs on), whatever instrument
the execution mapper trades.
"""

from __future__ import annotations

import dataclasses
from abc import ABC
from collections.abc import Callable
from dataclasses import dataclass
from datetime import time
from typing import ClassVar

import pandas as pd

from backtestlab.core.enums import ExitReason, Side
from backtestlab.core.interfaces import IndicatorRequirement, StrategyContext
from backtestlab.core.models import Position
from backtestlab.core.timeframe import Timeframe

SESSION_LAST = "_session_last"
"""Bool column the engine adds to intraday primary bars: True on each session's last bar."""


@dataclass(frozen=True, slots=True)
class ExitDecision:
    reason: ExitReason
    at_close: bool = False
    """Fill at this bar's close instead of the next bar's open."""
    note: str = ""


class ExitRule(ABC):  # noqa: B024 - every hook is optional
    """Base for exit rules. Override any of the hooks."""

    priority: ClassVar[int] = 50
    """Order of ``initial``: stops (10) run before targets (20)."""

    def requirements(self) -> tuple[IndicatorRequirement, ...]:
        """Indicators this rule reads (the engine computes them with the strategy's)."""
        return ()

    def initial(
        self,
        ctx: StrategyContext,
        side: Side,
        entry: float,
        stop: float | None,
        target: float | None,
    ) -> tuple[float | None, float | None]:
        """Stop and target for a new position at ``entry``."""
        return stop, target

    def update(self, ctx: StrategyContext, position: Position) -> float | None:
        """A new stop at this bar's close (only applied if tighter), or ``None``."""
        return None

    def check(self, ctx: StrategyContext, position: Position) -> ExitDecision | None:
        """Exit at this bar's close?"""
        return None

    def describe(self) -> str:
        fields = ", ".join(f"{k}={v}" for k, v in vars_of(self).items() if v is not None)
        return f"{type(self).__name__}({fields})"


def vars_of(obj: object) -> dict[str, object]:
    if not dataclasses.is_dataclass(obj):
        return {}
    return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}


def _one(name: str, **options: float | None) -> None:
    given = [k for k, v in options.items() if v is not None]
    if len(given) != 1:
        raise ValueError(
            f"{name} needs exactly one of {', '.join(options)} (got {given or 'none'})"
        )
    for k in given:
        value = options[k]
        if value is not None and value <= 0:
            raise ValueError(f"{name} {k} must be positive")


def _atr_requirement(length: int, timeframe: Timeframe | None) -> IndicatorRequirement:
    alias = f"_atr_{length}" + (f"_{timeframe.name}" if timeframe else "")
    return IndicatorRequirement("atr", {"length": length}, alias=alias, timeframe=timeframe)


def _atr(ctx: StrategyContext, length: int, timeframe: Timeframe | None) -> float:
    return ctx.indicator(_atr_requirement(length, timeframe).column, timeframe)


def _offset(side: Side, price: float, distance: float, *, toward_loss: bool) -> float:
    sign = -side.sign if toward_loss else side.sign
    return price + sign * distance


def _valid(v: float) -> bool:
    return not pd.isna(v) and v > 0


# --------------------------------------------------------------------------- stops


@dataclass(frozen=True, slots=True)
class FixedStop(ExitRule):
    """Stop a fixed ``pct`` (percent) or ``points`` away from the entry."""

    pct: float | None = None
    points: float | None = None
    priority: ClassVar[int] = 10

    def __post_init__(self) -> None:
        _one("FixedStop", pct=self.pct, points=self.points)

    def initial(
        self,
        ctx: StrategyContext,
        side: Side,
        entry: float,
        stop: float | None,
        target: float | None,
    ) -> tuple[float | None, float | None]:
        if stop is None:
            dist = entry * self.pct / 100.0 if self.pct is not None else float(self.points or 0)
            level = _offset(side, entry, dist, toward_loss=True)
            stop = level if level > 0 else None
        return stop, target


@dataclass(frozen=True, slots=True)
class AtrStop(ExitRule):
    """Stop ``multiple`` x ATR(``length``) away from the entry (ATR of the signal bar)."""

    multiple: float = 2.0
    length: int = 14
    timeframe: Timeframe | None = None
    priority: ClassVar[int] = 10

    def __post_init__(self) -> None:
        _one("AtrStop", multiple=self.multiple)

    def requirements(self) -> tuple[IndicatorRequirement, ...]:
        return (_atr_requirement(self.length, self.timeframe),)

    def initial(
        self,
        ctx: StrategyContext,
        side: Side,
        entry: float,
        stop: float | None,
        target: float | None,
    ) -> tuple[float | None, float | None]:
        if stop is None:
            atr = _atr(ctx, self.length, self.timeframe)
            if _valid(atr):
                level = _offset(side, entry, self.multiple * atr, toward_loss=True)
                stop = level if level > 0 else None
        return stop, target


# --------------------------------------------------------------------------- targets


@dataclass(frozen=True, slots=True)
class FixedTarget(ExitRule):
    """Target a fixed ``pct`` (percent) or ``points`` away from the entry."""

    pct: float | None = None
    points: float | None = None
    priority: ClassVar[int] = 20

    def __post_init__(self) -> None:
        _one("FixedTarget", pct=self.pct, points=self.points)

    def initial(
        self,
        ctx: StrategyContext,
        side: Side,
        entry: float,
        stop: float | None,
        target: float | None,
    ) -> tuple[float | None, float | None]:
        if target is None:
            dist = entry * self.pct / 100.0 if self.pct is not None else float(self.points or 0)
            level = _offset(side, entry, dist, toward_loss=False)
            target = level if level > 0 else None
        return stop, target


@dataclass(frozen=True, slots=True)
class AtrTarget(ExitRule):
    """Target ``multiple`` x ATR(``length``) away from the entry."""

    multiple: float = 3.0
    length: int = 14
    timeframe: Timeframe | None = None
    priority: ClassVar[int] = 20

    def __post_init__(self) -> None:
        _one("AtrTarget", multiple=self.multiple)

    def requirements(self) -> tuple[IndicatorRequirement, ...]:
        return (_atr_requirement(self.length, self.timeframe),)

    def initial(
        self,
        ctx: StrategyContext,
        side: Side,
        entry: float,
        stop: float | None,
        target: float | None,
    ) -> tuple[float | None, float | None]:
        if target is None:
            atr = _atr(ctx, self.length, self.timeframe)
            if _valid(atr):
                level = _offset(side, entry, self.multiple * atr, toward_loss=False)
                target = level if level > 0 else None
        return stop, target


@dataclass(frozen=True, slots=True)
class RiskRewardTarget(ExitRule):
    """Target ``rr`` times the stop distance (no target when the position has no stop)."""

    rr: float = 2.0
    priority: ClassVar[int] = 20

    def __post_init__(self) -> None:
        _one("RiskRewardTarget", rr=self.rr)

    def initial(
        self,
        ctx: StrategyContext,
        side: Side,
        entry: float,
        stop: float | None,
        target: float | None,
    ) -> tuple[float | None, float | None]:
        if target is None and stop is not None:
            risk = abs(entry - stop)
            level = _offset(side, entry, self.rr * risk, toward_loss=False)
            target = level if level > 0 and risk > 0 else None
        return stop, target


# --------------------------------------------------------------------------- dynamic exits


@dataclass(frozen=True, slots=True)
class TrailingStop(ExitRule):
    """Stop trailing the best price since entry by ``pct``, ``points`` or ``atr`` x ATR.

    Only ever tightens. With ``activate_pct`` it starts trailing once the position is that
    many percent in profit (best price vs entry).
    """

    pct: float | None = None
    points: float | None = None
    atr: float | None = None
    length: int = 14
    activate_pct: float | None = None
    priority: ClassVar[int] = 30
    reason: ClassVar[ExitReason] = ExitReason.TRAILING_STOP

    def __post_init__(self) -> None:
        _one("TrailingStop", pct=self.pct, points=self.points, atr=self.atr)

    def requirements(self) -> tuple[IndicatorRequirement, ...]:
        return (_atr_requirement(self.length, None),) if self.atr is not None else ()

    def update(self, ctx: StrategyContext, position: Position) -> float | None:
        best = position.max_favorable_price or position.entry_price
        side = position.side
        if self.activate_pct is not None:
            gain = side.sign * (best - position.entry_price) / position.entry_price * 100.0
            if gain < self.activate_pct:
                return None
        if self.pct is not None:
            dist = best * self.pct / 100.0
        elif self.points is not None:
            dist = self.points
        else:
            atr = _atr(ctx, self.length, None)
            if not _valid(atr):
                return None
            dist = float(self.atr or 0) * atr
        level = _offset(side, best, dist, toward_loss=True)
        return level if level > 0 else None


@dataclass(frozen=True, slots=True)
class TimeExit(ExitRule):
    """Exit after the position has been held ``bars`` bars (at the next open)."""

    bars: int = 20

    def __post_init__(self) -> None:
        if self.bars < 1:
            raise ValueError("TimeExit bars must be >= 1")

    def check(self, ctx: StrategyContext, position: Position) -> ExitDecision | None:
        if position.bars_held >= self.bars:
            return ExitDecision(ExitReason.TIME_EXIT, note=f"held {position.bars_held} bars")
        return None


@dataclass(frozen=True, slots=True)
class NextOpenExit(ExitRule):
    """Exit at the open of the first bar after the entry bar (an overnight hold).

    With the ``same_close`` fill model this is buy-at-close / sell-at-next-open (BTST); with
    ``next_open`` the position is held for exactly one bar, open to open. The engine applies
    it at the open, before stops and targets, so the exit price is that bar's open.
    """

    def describe(self) -> str:
        return "NextOpenExit()"


@dataclass(frozen=True, slots=True)
class IndicatorExit(ExitRule):
    """Exit at the next open when ``when(ctx, position)`` is true at a bar's close."""

    when: Callable[[StrategyContext, Position], bool]
    label: str = "indicator exit"

    def check(self, ctx: StrategyContext, position: Position) -> ExitDecision | None:
        if self.when(ctx, position):
            return ExitDecision(ExitReason.SIGNAL, note=self.label)
        return None

    def describe(self) -> str:
        return f"IndicatorExit({self.label})"


@dataclass(frozen=True, slots=True)
class EndOfDayExit(ExitRule):
    """Flat by the end of each session on intraday timeframes (no-op on 1D and above).

    Exits at the close of the session's last bar, or of the first bar ending at or after
    ``at`` (e.g. ``time(15, 15)``).
    """

    at: time | None = None

    def check(self, ctx: StrategyContext, position: Position) -> ExitDecision | None:
        if not ctx.timeframe.is_intraday:
            return None
        bar = ctx.bar
        if self.at is not None:
            try:
                end = bar.bar_end
            except KeyError:
                end = bar.timestamp + ctx.timeframe.duration
            if end.time() >= self.at:
                return ExitDecision(ExitReason.END_OF_DAY, at_close=True)
            return None
        try:
            last = bool(bar.value(SESSION_LAST))
        except KeyError:
            return None
        return ExitDecision(ExitReason.END_OF_DAY, at_close=True) if last else None


def sorted_rules(rules: tuple[ExitRule, ...]) -> list[ExitRule]:
    return sorted(rules, key=lambda r: r.priority)


__all__ = [
    "SESSION_LAST",
    "AtrStop",
    "AtrTarget",
    "EndOfDayExit",
    "ExitDecision",
    "ExitRule",
    "FixedStop",
    "FixedTarget",
    "IndicatorExit",
    "NextOpenExit",
    "RiskRewardTarget",
    "TimeExit",
    "TrailingStop",
    "sorted_rules",
]
