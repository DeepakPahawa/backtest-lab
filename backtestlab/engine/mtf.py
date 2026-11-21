"""Multi-timeframe context: higher-timeframe bars and indicators without lookahead.

A strategy runs on a *primary* timeframe and may confirm on higher ones::

    class MyStrategy(Strategy[...]):
        def primary_timeframe(self):  return Timeframe.H1
        def required_timeframes(self): return (Timeframe.H4, Timeframe.D1, Timeframe.W1)
        def required_indicators(self):
            return (IndicatorRequirement("rsi", {"length": 14}, timeframe=Timeframe.H4),)

        def on_bar(self, ctx):
            h4_rsi = ctx.indicator("rsi", Timeframe.H4)    # last CLOSED 4H bar's RSI
            weekly = ctx.data(Timeframe.W1).value("close")  # last CLOSED week's close

Alignment is on ``bar_end``: at a primary bar ending at E, a higher-timeframe bar is visible
only if its ``bar_end <= E``. This is "shift by one and forward-fill" done on close times, so a
4H bar still forming (09:15-13:15 seen from the 11:15 1H bar) is never visible; the strategy
sees the previous 13:15-15:30 bar instead. Higher-timeframe indicators are computed on that
timeframe's own bars (causal), then aligned the same way.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import numpy as np
import pandas as pd

from backtestlab.core.bars import BarView
from backtestlab.core.interfaces import IndicatorRequirement, Strategy, StrategyContext
from backtestlab.core.models import Instrument
from backtestlab.core.registry import get_indicator
from backtestlab.core.timeframe import Timeframe
from backtestlab.indicators.cache import IndicatorCache

RESERVED_COLUMNS = frozenset(
    {"open", "high", "low", "close", "volume", "oi", "bar_start", "bar_end"}
)


class AlignmentError(ValueError):
    """Frames cannot be aligned safely (missing/unsorted bar_end, wrong timeframe order)."""


@dataclass(frozen=True, slots=True)
class TimeframePlan:
    primary: Timeframe
    confirm: tuple[Timeframe, ...] = ()

    def __post_init__(self) -> None:
        for tf in self.confirm:
            if not tf.is_higher_than(self.primary):
                raise AlignmentError(
                    f"Confirm timeframe {tf.value} must be higher than primary {self.primary.value}"
                )
        if len(set(self.confirm)) != len(self.confirm):
            raise AlignmentError("Confirm timeframes contain duplicates")

    @classmethod
    def for_strategy(cls, strategy: Strategy[Any], default_primary: Timeframe) -> TimeframePlan:
        primary = strategy.primary_timeframe() or default_primary
        return cls(primary, tuple(strategy.required_timeframes()))

    @property
    def all(self) -> tuple[Timeframe, ...]:
        return (self.primary, *self.confirm)


def last_closed_index(primary_end: np.ndarray, higher_end: np.ndarray) -> np.ndarray:
    """For each primary bar end, the index of the last higher bar with ``bar_end <= it``
    (-1 when none has closed). Both arrays are int64 nanoseconds, ascending."""
    return np.searchsorted(higher_end, primary_end, side="right").astype(np.int64) - 1


def _ends(frame: pd.DataFrame, tf: Timeframe) -> np.ndarray:
    if "bar_end" not in frame.columns:
        raise AlignmentError(f"{tf.value} frame has no bar_end column")
    ends = pd.DatetimeIndex(frame["bar_end"]).as_unit("ns").asi8
    if len(ends) > 1 and (np.diff(ends) < 0).any():
        raise AlignmentError(f"{tf.value} bar_end is not ascending")
    starts = pd.DatetimeIndex(frame.index).as_unit("ns").asi8
    if (ends <= starts).any():
        raise AlignmentError(f"{tf.value} has bars whose bar_end is not after bar_start")
    return ends


def compute_indicators(
    frame: pd.DataFrame,
    requirements: Sequence[IndicatorRequirement],
    cache: IndicatorCache | None = None,
) -> pd.DataFrame:
    """``frame`` with each requirement's output joined as column ``req.column`` (a frame
    output becomes ``{column}_{sub}``). With ``cache``, outputs are reused across calls for
    the same (symbol, timeframe, indicator, params) when the bars are unchanged."""
    out = frame.copy()
    for req in requirements:
        ind = get_indicator(req.name).from_config(req.params)
        values = ind.compute(frame) if cache is None else cache.compute(ind, frame)
        if isinstance(values, pd.DataFrame):
            cols = {c: f"{req.column}_{c}" for c in values.columns}
            values = values.rename(columns=cols)
            names = list(cols.values())
        else:
            values = values.rename(req.column)
            names = [req.column]
        clash = [n for n in names if n in RESERVED_COLUMNS or n in out.columns]
        if clash:
            raise AlignmentError(f"Indicator column(s) {', '.join(clash)} already exist")
        out = out.join(values)
    return out


class FrameLoader(Protocol):
    def load(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> pd.DataFrame: ...


class MultiTimeframeFeed:
    """Primary bars plus higher-timeframe bars, each with indicators, aligned on ``bar_end``.

    ``frames`` maps every timeframe in ``plan.all`` to a bar frame carrying ``bar_end``.
    Higher-timeframe frames should start well before the primary one so their indicators
    are warm.
    """

    def __init__(
        self,
        plan: TimeframePlan,
        frames: Mapping[Timeframe, pd.DataFrame],
        indicators: Sequence[IndicatorRequirement] = (),
        cache: IndicatorCache | None = None,
    ) -> None:
        missing = [tf.value for tf in plan.all if tf not in frames]
        if missing:
            raise AlignmentError(f"No frame for {', '.join(missing)}")
        self.plan = plan
        by_tf: dict[Timeframe, list[IndicatorRequirement]] = {tf: [] for tf in plan.all}
        for req in indicators:
            tf = req.timeframe or plan.primary
            if tf not in by_tf:
                raise AlignmentError(
                    f"Indicator {req.column!r} wants {tf.value}, which is not in the plan"
                )
            by_tf[tf].append(req)
        self.frames: dict[Timeframe, pd.DataFrame] = {
            tf: compute_indicators(frames[tf], by_tf[tf], cache) for tf in plan.all
        }
        primary_end = _ends(self.frames[plan.primary], plan.primary)
        self.pointers: dict[Timeframe, np.ndarray] = {
            tf: last_closed_index(primary_end, _ends(self.frames[tf], tf)) for tf in plan.confirm
        }

    @classmethod
    def load(
        cls,
        loader: FrameLoader,
        instrument: Instrument,
        plan: TimeframePlan,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        indicators: Sequence[IndicatorRequirement] = (),
        cache: IndicatorCache | None = None,
    ) -> MultiTimeframeFeed:
        """Primary bars in ``[start, end]``; higher timeframes from all history up to ``end``
        (for indicator warm-up; bars still open at ``end`` are never visible)."""
        frames = {plan.primary: loader.load(instrument, plan.primary, start, end)}
        for tf in plan.confirm:
            frames[tf] = loader.load(instrument, tf, None, end)
        return cls(plan, frames, indicators, cache)

    @property
    def primary(self) -> pd.DataFrame:
        return self.frames[self.plan.primary]

    def __len__(self) -> int:
        return len(self.primary)

    def closed_index(self, timeframe: Timeframe, i: int) -> int:
        """Row of ``timeframe`` visible at primary bar ``i`` (-1: none closed yet)."""
        return int(self.pointers[timeframe][i])

    def advance(self, ctx: StrategyContext, i: int) -> None:
        """Point ``ctx`` at primary bar ``i`` and the higher bars closed by its end."""
        ctx.timeframe = self.plan.primary
        ctx.confirm = self.plan.confirm
        ctx.view = BarView(self.primary, i)
        frames: dict[Timeframe, BarView] = {}
        for tf in self.plan.confirm:
            j = self.closed_index(tf, i)
            if j >= 0:
                frames[tf] = BarView(self.frames[tf], j)
        ctx.frames = frames

    def context(self, instrument: Instrument, i: int = 0) -> StrategyContext:
        ctx = StrategyContext(instrument=instrument, timeframe=self.plan.primary)
        self.advance(ctx, i)
        return ctx

    def aligned(self, timeframe: Timeframe, column: str) -> pd.Series:
        """``column`` of ``timeframe`` on the primary index, last closed bar only (vectorised
        equivalent of :meth:`advance`, for ``Strategy.prepare``)."""
        if timeframe is self.plan.primary:
            return self.primary[column].copy()
        src = self.frames[timeframe][column].to_numpy()
        ptr = self.pointers[timeframe]
        values = (
            np.where(ptr >= 0, src[np.clip(ptr, 0, None)], np.nan)
            if len(src)
            else (np.full(len(ptr), np.nan))
        )
        return pd.Series(values, index=self.primary.index, name=f"{column}_{timeframe.value}")
