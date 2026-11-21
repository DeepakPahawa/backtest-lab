"""Plugin interfaces. Every strategy, indicator, pattern, cost/fill model and sizer
implements one of these; the engine only ever talks to these types.

Configurable plugins subclass :class:`Plugin` with a pydantic params model::

    class SmaCrossParams(BaseModel):
        fast: int = 10
        slow: int = 30

    @register_strategy("sma_cross")
    class SmaCross(Strategy[SmaCrossParams]):
        params_model = SmaCrossParams
        ...

    SmaCross.from_config({"fast": 5})  # validated -> SmaCross(SmaCrossParams(fast=5, slow=30))
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Literal, Protocol, Self, cast, runtime_checkable

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from backtestlab.core.bars import BarRow, BarView
from backtestlab.core.enums import Exchange, OrderSide, PriceSource, Side, TradeOutcome
from backtestlab.core.market import ISTDatetime
from backtestlab.core.models import CostBreakdown, Fill, Instrument, Order, Signal, Trade
from backtestlab.core.timeframe import Timeframe


class Params(BaseModel):
    """Base for plugin parameter models: immutable, unknown keys rejected."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class NoParams(Params):
    pass


class SourcedParams(Params):
    """Params for anything computed on a selectable price source."""

    source: PriceSource = Field(default=PriceSource.CLOSE, description="Price to compute on")


class Plugin[P: Params](ABC):  # noqa: B024 - abstract via subclasses
    """Base for configurable plugins. ``name`` is set by the registry decorator."""

    name: ClassVar[str] = ""
    version: ClassVar[str] = "1.0.0"
    params_model: ClassVar[type[Params]] = NoParams

    def __init__(self, params: P | None = None) -> None:
        self.params: P = params if params is not None else cast(P, self.params_model())

    @classmethod
    def from_config(cls, raw: Mapping[str, Any] | None = None) -> Self:
        """Build from untrusted config (YAML/JSON/API), validating params."""
        return cls(cast(P, cls.params_model.model_validate(dict(raw or {}))))

    @classmethod
    def params_schema(cls) -> dict[str, Any]:
        """JSON Schema of the params, for rendering config forms in the API/UI."""
        return cls.params_model.model_json_schema()

    @classmethod
    def summary(cls) -> str:
        """First line of the class docstring (empty if undocumented)."""
        doc = cls.__dict__.get("__doc__")
        if not doc:
            return ""
        return inspect.cleandoc(doc).splitlines()[0]

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.params!r})"


# --------------------------------------------------------------------------- indicators


class Indicator[P: Params](Plugin[P]):
    """Vectorised, causal indicator: output at bar t uses only bars <= t.

    ``compute`` returns a Series named after the indicator, or a DataFrame for multi-output
    indicators (e.g. VWAP with bands). See ``docs/indicators.md`` for how to add one.
    """

    @abstractmethod
    def compute(self, bars: pd.DataFrame) -> pd.Series | pd.DataFrame:
        """Return values aligned to ``bars.index``; NaN during warm-up."""

    @property
    def warmup_bars(self) -> int:
        """Bars needed before the output is valid (the first ``warmup_bars`` values are NaN)."""
        return 0


# --------------------------------------------------------------------------- patterns

PatternKind = Literal["candlestick", "chart"]


class KeyPoint(BaseModel):
    """A labelled price point of a pattern (a peak, a shoulder, the cup bottom...)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    timestamp: ISTDatetime
    price: float


class TrendLine(BaseModel):
    """A straight line of a pattern (neckline, triangle side...) between two bars."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    start: ISTDatetime
    start_price: float
    end: ISTDatetime
    end_price: float


class PatternEvent(BaseModel):
    """A detected pattern, reported on the bar where it is *confirmed* (never earlier).

    ``timestamp`` (alias :attr:`confirmed_at`) is the bar whose close confirms the pattern: the
    breakout close for chart patterns, the last candle for candlestick patterns. Nothing after
    that bar was used to emit the event. ``start`` / ``end`` bound the formation itself
    (``end`` is its last key point, before the breakout). ``direction`` is ``None`` for
    neutral patterns (e.g. doji).

    ``level`` is the neckline / trendline value the breakout closed beyond, ``target`` the
    measured-move projection and ``invalidation`` the price that proves the pattern wrong
    (the stop used for pattern statistics).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pattern: str
    timestamp: ISTDatetime
    start: ISTDatetime | None = None
    end: ISTDatetime | None = None
    direction: Side | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    points: tuple[KeyPoint, ...] = ()
    lines: tuple[TrendLine, ...] = ()
    level: float | None = None
    target: float | None = None
    invalidation: float | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @property
    def confirmed_at(self) -> datetime:
        return self.timestamp

    @property
    def bias(self) -> Literal["bullish", "bearish", "neutral"]:
        if self.direction is None:
            return "neutral"
        return "bullish" if self.direction is Side.LONG else "bearish"


class PatternDetector[P: Params](Plugin[P]):
    """Causal pattern detector. Must not use bars after an event's ``timestamp`` to emit it.

    ``detect`` takes OHLCV bars (any timeframe) indexed by bar start and returns events in
    ``timestamp`` order. ``patterns`` lists the event names the detector can emit.
    """

    kind: ClassVar[PatternKind] = "candlestick"
    patterns: ClassVar[tuple[str, ...]] = ()

    @abstractmethod
    def detect(self, bars: pd.DataFrame) -> list[PatternEvent]: ...

    def warmup_bars(self) -> int:
        return 0

    @staticmethod
    def to_series(events: Sequence[PatternEvent], index: pd.DatetimeIndex) -> pd.Series:
        """+1 bullish / -1 bearish / 0 none, aligned to ``index`` (for vectorised strategies)."""
        values = np.zeros(len(index), dtype=np.int8)
        for e in events:
            if e.direction is not None and e.timestamp in index:
                values[index.get_loc(e.timestamp)] = e.direction.sign
        return pd.Series(values, index=index, dtype="int8")


# --------------------------------------------------------------------------- strategies


@dataclass(frozen=True, slots=True)
class IndicatorRequirement:
    """An indicator a strategy needs precomputed, available as column(s) prefixed ``alias``."""

    name: str
    params: Mapping[str, Any] = field(default_factory=dict)
    alias: str = ""
    timeframe: Timeframe | None = None
    """``None`` means the strategy's primary timeframe."""

    @property
    def column(self) -> str:
        return self.alias or self.name


class TimeframeNotReadyError(LookupError):
    """A higher timeframe has no fully closed bar yet at the current primary bar."""


@dataclass(slots=True)
class StrategyContext:
    """What a strategy sees. The engine owns it and advances ``view`` bar by bar.

    ``view`` cannot reach bars after the current one. ``frames`` holds a view per confirm
    timeframe (``required_timeframes``) that ends at the LAST FULLY CLOSED bar of that
    timeframe, i.e. the last bar whose ``bar_end`` is at or before the current primary bar's
    ``bar_end``. A higher-timeframe bar that is still forming is never visible.

    Strategies read it through :meth:`data` and :meth:`indicator`.
    """

    instrument: Instrument
    timeframe: Timeframe
    view: BarView | None = None
    position: int = 0
    """Signed open quantity (+ long, - short, 0 flat)."""
    equity: float = 0.0
    frames: dict[Timeframe, BarView] = field(default_factory=dict)
    confirm: tuple[Timeframe, ...] = ()
    """The higher timeframes this run provides (a timeframe may be absent from ``frames``
    until its first bar closes)."""
    state: dict[str, Any] = field(default_factory=dict)
    """Scratch space a strategy may use between bars."""

    @property
    def bar(self) -> BarView:
        if self.view is None:
            raise RuntimeError("No current bar: on_bar was called before the engine set a view")
        return self.view

    @property
    def is_flat(self) -> bool:
        return self.position == 0

    def data(self, timeframe: Timeframe | None = None) -> BarView:
        """Bars of ``timeframe`` up to the last closed one (the current bar for the primary).

        Raises :class:`TimeframeNotReadyError` before the first higher-timeframe bar closes,
        and ``KeyError`` for a timeframe the strategy did not request.
        """
        if timeframe is None or timeframe is self.timeframe:
            return self.bar
        if timeframe not in self.confirm:
            requested = ", ".join(tf.value for tf in self.confirm) or "none"
            raise KeyError(
                f"{timeframe.value} was not requested in required_timeframes (have {requested})"
            )
        view = self.frames.get(timeframe)
        if view is None:
            raise TimeframeNotReadyError(
                f"No {timeframe.value} bar has closed yet at {self.bar.timestamp.isoformat()}"
            )
        return view

    def ready(self, timeframe: Timeframe) -> bool:
        """Whether ``timeframe`` has a closed bar at the current primary bar."""
        return timeframe is self.timeframe or timeframe in self.frames

    def indicator(self, name: str, timeframe: Timeframe | None = None, ago: int = 0) -> float:
        """Value of indicator column ``name`` on ``timeframe`` (``ago`` closed bars back).

        NaN while the higher timeframe has no closed bar, or ``ago`` reaches before its first.
        """
        tf = timeframe or self.timeframe
        if not self.ready(tf):
            if tf not in self.confirm:
                self.data(tf)  # raises KeyError
            return float("nan")
        view = self.data(tf)
        if ago > view.i:
            return float("nan")
        return view.value(name, ago)


class Strategy[P: Params](Plugin[P]):
    """A trading strategy. One file per strategy in ``backtestlab/strategies/``.

    Lifecycle per instrument:

    1. ``prepare(bars)`` once: add vectorised, causal feature columns.
    2. ``on_init(ctx)`` once, before the first bar.
    3. ``on_bar(ctx)`` at the close of each bar after warm-up. A signal emitted on bar t is
       filled by the fill model on bar t+1 or later.
    """

    def primary_timeframe(self) -> Timeframe | None:
        """The timeframe ``on_bar`` runs on; ``None`` means the run config's timeframe."""
        return None

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        """Confirm timeframes, each higher than the primary (e.g. ``(H4, D1, W1)``).

        Values from these are only ever from their last fully closed bar.
        """
        return ()

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        """Indicators the engine computes and joins onto the bars before ``prepare``."""
        return ()

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        """Return ``bars`` with added feature columns. Features must be causal."""
        return bars

    def on_init(self, ctx: StrategyContext) -> None:
        """Called once per instrument before the first bar."""

    @abstractmethod
    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        """Decide at the close of ``ctx.bar``."""

    def warmup_bars(self) -> int:
        """Bars to skip before ``on_bar`` is first called."""
        return 0


# --------------------------------------------------------------------------- execution models


class CostModel[P: Params](Plugin[P]):
    """Statutory and broker charges for a single fill (brokerage, STT, fees, GST, stamp)."""

    @abstractmethod
    def costs(self, fill: Fill, instrument: Instrument, *, is_entry: bool) -> CostBreakdown: ...


class SlippageModel[P: Params](Plugin[P]):
    """Moves a reference price against the trader to model spread and impact."""

    @abstractmethod
    def apply(
        self, price: float, side: OrderSide, quantity: int, bar: BarRow, instrument: Instrument
    ) -> float:
        """Return the slipped price: >= ``price`` for buys, <= ``price`` for sells."""


class FillModel[P: Params](Plugin[P]):
    """Turns an order into a fill on the given bar, which is always after the signal bar."""

    @abstractmethod
    def fill(self, order: Order, bar: BarRow, instrument: Instrument) -> Fill | None:
        """Return ``None`` if the order does not fill on this bar."""


class PositionSizer[P: Params](Plugin[P]):
    """Decides quantity for an entry signal. Result must be a multiple of ``lot_size``."""

    @abstractmethod
    def size(self, signal: Signal, price: float, equity: float, instrument: Instrument) -> int: ...


class OutcomeClassifier[P: Params](Plugin[P]):
    """Decides whether a closed trade counts as SUCCESS, FAILURE or BREAKEVEN."""

    @abstractmethod
    def classify(self, trade: Trade) -> TradeOutcome: ...

    def apply(self, trade: Trade) -> Trade:
        return trade.with_outcome(self.classify(trade))


# --------------------------------------------------------------------------- data access


class DataSource[P: Params](Plugin[P]):
    """Where raw candles and the instrument master come from (Kite, CSV, a vendor)."""

    @abstractmethod
    def get_instruments(self, exchange: Exchange | None = None) -> list[Instrument]:
        """Instrument master, optionally for one exchange."""

    @abstractmethod
    def get_history(
        self, instrument: Instrument, timeframe: Timeframe, start: datetime, end: datetime
    ) -> pd.DataFrame:
        """Bars in ``[start, end]`` as a valid bar frame (see ``validate_bars``)."""

    def supports(self, timeframe: Timeframe) -> bool:
        """Whether ``get_history`` serves this timeframe natively."""
        return True


@runtime_checkable
class CandleStore(Protocol):
    """Local candle storage (Parquet + DuckDB in production)."""

    def write(self, instrument: Instrument, timeframe: Timeframe, bars: pd.DataFrame) -> int:
        """Upsert bars; return the number of rows written."""
        ...

    def read(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> pd.DataFrame: ...

    def available_range(
        self, instrument: Instrument, timeframe: Timeframe
    ) -> tuple[datetime, datetime] | None: ...
