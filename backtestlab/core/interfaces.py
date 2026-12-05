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
import math
from abc import ABC, abstractmethod
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, Self, cast, runtime_checkable

import annotated_types as at
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from backtestlab.core.bars import BarRow, BarView
from backtestlab.core.enums import (
    Exchange,
    OrderSide,
    OrderType,
    PriceSource,
    Product,
    Side,
    SignalAction,
    TradeOutcome,
)
from backtestlab.core.market import ISTDatetime
from backtestlab.core.models import (
    CostBreakdown,
    Fill,
    Instrument,
    Order,
    Position,
    Signal,
    Trade,
)
from backtestlab.core.timeframe import Timeframe

if TYPE_CHECKING:
    from backtestlab.core.exits import ExitRule


class Params(BaseModel):
    """Base for plugin parameter models: immutable, unknown keys rejected.

    Declare optimisable params with :func:`param` (a ``Field`` with a search range)::

        class MyParams(Params):
            fast: int = param(10, ge=2, le=50, step=2, description="Fast MA length")
            kind: str = param("ema", choices=("sma", "ema"))

        MyParams.search_space()  # {"fast": SearchDim(low=2, high=50, step=2), "kind": ...}
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    @classmethod
    def search_space(cls) -> dict[str, SearchDim]:
        """The optimisation range of every param declared with a ``step`` or ``choices``."""
        out: dict[str, SearchDim] = {}
        for name, f in cls.model_fields.items():
            extra = f.json_schema_extra
            opt = extra.get("optimize") if isinstance(extra, dict) else None
            if not isinstance(opt, dict):
                continue
            choices = opt.get("choices")
            if isinstance(choices, list):
                out[name] = SearchDim(name, choices=tuple(choices))
                continue
            low, high = opt.get("low"), opt.get("high")
            for m in f.metadata:
                if low is None and isinstance(m, at.Ge | at.Gt):
                    low = cast(Any, m).ge if isinstance(m, at.Ge) else cast(Any, m).gt
                if high is None and isinstance(m, at.Le | at.Lt):
                    high = cast(Any, m).le if isinstance(m, at.Le) else cast(Any, m).lt
            if low is None or high is None:
                raise ValueError(f"Param {name!r} has a step but no range (give ge/le or low/high)")
            out[name] = SearchDim(
                name, low=cast(float, low), high=cast(float, high), step=cast(float, opt["step"])
            )
        return out


@dataclass(frozen=True, slots=True)
class SearchDim:
    """One optimisation dimension: a numeric grid ``low..high`` by ``step``, or ``choices``."""

    name: str
    low: float | None = None
    high: float | None = None
    step: float | None = None
    choices: tuple[Any, ...] = ()

    def values(self) -> list[Any]:
        if self.choices:
            return list(self.choices)
        assert self.low is not None
        assert self.high is not None
        assert self.step is not None
        n = math.floor((self.high - self.low) / self.step + 1e-9)
        integral = all(float(v).is_integer() for v in (self.low, self.step))
        vals = [self.low + k * self.step for k in range(n + 1)]
        return [int(v) for v in vals] if integral else [round(v, 10) for v in vals]


def param(
    default: Any,
    *,
    ge: float | None = None,
    le: float | None = None,
    gt: float | None = None,
    lt: float | None = None,
    step: float | None = None,
    low: float | None = None,
    high: float | None = None,
    choices: Iterable[Any] | None = None,
    description: str = "",
) -> Any:
    """A params field with validation bounds and an optional optimisation range.

    ``ge`` / ``le`` / ``gt`` / ``lt`` validate. ``step`` (with ``low`` / ``high``, defaulting to
    the bounds) or ``choices`` mark the param as optimisable (see :meth:`Params.search_space`).
    """
    opt: dict[str, Any] = {}
    if choices is not None:
        opt["choices"] = list(choices)
    elif step is not None:
        if step <= 0:
            raise ValueError("step must be positive")
        opt = {"step": step, "low": low, "high": high}
        opt = {k: v for k, v in opt.items() if v is not None}
    extra: dict[str, Any] = {"optimize": opt} if opt else {}
    return Field(
        default=default,
        ge=ge,
        le=le,
        gt=gt,
        lt=lt,
        description=description or None,
        json_schema_extra=extra or None,
    )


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


@dataclass(frozen=True, slots=True)
class PatternRequirement:
    """Pattern events a strategy wants, detected on ``timeframe`` (``None``: primary).

    ``name`` is a detector name (``double_bottom``) or an event name a detector emits.
    Events become visible through :meth:`StrategyContext.patterns` only once the bar that
    confirms them has closed.
    """

    name: str
    params: Mapping[str, Any] = field(default_factory=dict)
    timeframe: Timeframe | None = None


@dataclass(frozen=True, slots=True)
class VisibleEvent:
    """A pattern event with the primary bar index from which it is visible."""

    visible_at: int
    timeframe: Timeframe
    source: str
    """The requirement name that produced it."""
    event: PatternEvent


class PatternFeed:
    """Every pattern event of a run, ordered by the primary bar at which it becomes visible."""

    __slots__ = ("_events", "_keys")

    def __init__(self, events: Iterable[VisibleEvent] = ()) -> None:
        self._events = sorted(events, key=lambda e: (e.visible_at, e.event.timestamp))
        self._keys = [e.visible_at for e in self._events]

    def upto(self, i: int) -> list[VisibleEvent]:
        """Events visible at primary bar ``i`` (confirmed at or before its close)."""
        return self._events[: bisect_right(self._keys, i)]

    def __len__(self) -> int:
        return len(self._events)


class TimeframeNotReadyError(LookupError):
    """A higher timeframe has no fully closed bar yet at the current primary bar."""


@dataclass(frozen=True, slots=True)
class FrameSet:
    """Every timeframe's bars (with requested indicators) for ``Strategy.prepare_frames``.

    :meth:`align` maps a higher-timeframe series onto the primary index using only the LAST
    FULLY CLOSED bar (``bar_end`` <= the primary bar's ``bar_end``), so vectorised features
    stay free of lookahead.
    """

    primary_timeframe: Timeframe
    frames: Mapping[Timeframe, pd.DataFrame]

    @property
    def primary(self) -> pd.DataFrame:
        return self.frames[self.primary_timeframe]

    def __getitem__(self, timeframe: Timeframe) -> pd.DataFrame:
        return self.frames[timeframe]

    def align(
        self, series: pd.Series, source: Timeframe, target: Timeframe | None = None
    ) -> pd.Series:
        """``series`` (indexed like ``source``'s frame) on ``target``'s index (default primary),
        each target bar seeing the last ``source`` bar closed by its end (NaN before)."""
        target = target or self.primary_timeframe
        if source is target:
            return series
        if not source.is_higher_than(target):
            raise ValueError(f"Cannot align {source.value} onto lower/equal {target.value}")
        src_end = _bar_ends(self.frames[source], source)
        dst = self.frames[target]
        ptr = np.searchsorted(src_end, _bar_ends(dst, target), side="right") - 1
        values = series.reindex(self.frames[source].index).to_numpy()
        out = (
            np.where(ptr >= 0, values[np.clip(ptr, 0, None)], np.nan)
            if len(values)
            else (np.full(len(ptr), np.nan))
        )
        return pd.Series(out, index=dst.index, name=series.name)


def _bar_ends(frame: pd.DataFrame, tf: Timeframe) -> np.ndarray:
    if "bar_end" not in frame.columns:
        raise KeyError(f"{tf.value} frame has no bar_end column")
    return cast(np.ndarray, pd.DatetimeIndex(frame["bar_end"]).as_unit("ns").asi8)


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
    open_position: Position | None = None
    """The open position on the signal series (entry, stop, target, bars held), if any."""
    pattern_feed: PatternFeed | None = None
    trades: list[Trade] = field(default_factory=list)
    """Trades closed so far in this run."""

    @property
    def bar(self) -> BarView:
        if self.view is None:
            raise RuntimeError("No current bar: on_bar was called before the engine set a view")
        return self.view

    @property
    def close(self) -> float:
        """Close of the current primary bar."""
        return self.bar.value("close")

    @property
    def is_flat(self) -> bool:
        return self.position == 0

    @property
    def is_long(self) -> bool:
        return self.position > 0

    @property
    def is_short(self) -> bool:
        return self.position < 0

    def history(self, n: int, timeframe: Timeframe | None = None) -> pd.DataFrame:
        """The last ``n`` closed bars of ``timeframe`` (fewer near the start), oldest first."""
        if n < 1:
            raise ValueError("history needs n >= 1")
        view = self.data(timeframe)
        return view.frame.iloc[-n:]

    def patterns(
        self,
        name: str | None = None,
        *,
        timeframe: Timeframe | None = None,
        within: int | None = None,
        direction: Side | None = None,
    ) -> list[PatternEvent]:
        """Pattern events confirmed so far (oldest first), optionally filtered by event or
        requirement ``name``, ``timeframe``, ``direction`` and how many primary bars ago they
        became visible (``within=0``: confirmed on this bar)."""
        if self.pattern_feed is None:
            return []
        i = self.bar.i
        out: list[PatternEvent] = []
        for ve in self.pattern_feed.upto(i):
            if name is not None and name not in (ve.event.pattern, ve.source):
                continue
            if timeframe is not None and ve.timeframe is not timeframe:
                continue
            if direction is not None and ve.event.direction is not direction:
                continue
            if within is not None and i - ve.visible_at > within:
                continue
            out.append(ve.event)
        return out

    def last_pattern(
        self,
        name: str | None = None,
        *,
        timeframe: Timeframe | None = None,
        within: int | None = None,
        direction: Side | None = None,
    ) -> PatternEvent | None:
        found = self.patterns(name, timeframe=timeframe, within=within, direction=direction)
        return found[-1] if found else None

    # ------------------------------------------------------------------ signal helpers

    def _signal(self, action: SignalAction, reason: str, **kw: Any) -> Signal:
        return Signal(
            timestamp=self.bar.timestamp,
            instrument=self.instrument.key,
            action=action,
            reason=reason,
            **kw,
        )

    def enter_long(
        self,
        reason: str = "",
        *,
        stop_loss: float | None = None,
        target: float | None = None,
        limit: float | None = None,
        stop_entry: float | None = None,
        valid_bars: int = 1,
        strength: float = 1.0,
        **metadata: JsonValue,
    ) -> Signal:
        """A long entry decided at this bar's close (filled on a later bar).

        Market by default; ``limit=`` buys only if price trades at or below it, ``stop_entry=``
        only if it trades at or above it, within ``valid_bars`` bars. ``strength`` ranks
        competing entries in portfolio mode.
        """
        return self._entry(
            SignalAction.ENTER_LONG,
            reason,
            stop_loss,
            target,
            limit,
            stop_entry,
            valid_bars,
            strength,
            metadata,
        )

    def enter_short(
        self,
        reason: str = "",
        *,
        stop_loss: float | None = None,
        target: float | None = None,
        limit: float | None = None,
        stop_entry: float | None = None,
        valid_bars: int = 1,
        strength: float = 1.0,
        **metadata: JsonValue,
    ) -> Signal:
        """A short entry; ``limit=`` sells at or above it, ``stop_entry=`` at or below it."""
        return self._entry(
            SignalAction.ENTER_SHORT,
            reason,
            stop_loss,
            target,
            limit,
            stop_entry,
            valid_bars,
            strength,
            metadata,
        )

    def _entry(  # noqa: PLR0917
        self,
        action: SignalAction,
        reason: str,
        stop_loss: float | None,
        target: float | None,
        limit: float | None,
        stop_entry: float | None,
        valid_bars: int,
        strength: float,
        metadata: dict[str, JsonValue],
    ) -> Signal:
        if limit is not None and stop_entry is not None:
            raise ValueError("Give limit= or stop_entry=, not both")
        order_type, price = OrderType.MARKET, None
        if limit is not None:
            order_type, price = OrderType.LIMIT, limit
        elif stop_entry is not None:
            order_type, price = OrderType.STOP, stop_entry
        return self._signal(
            action,
            reason,
            stop_loss=stop_loss,
            target=target,
            order_type=order_type,
            price=price,
            valid_bars=valid_bars,
            strength=strength,
            metadata=metadata,
        )

    def exit(self, reason: str = "", **metadata: JsonValue) -> Signal:
        """Close the open position (filled on a later bar)."""
        return self._signal(SignalAction.EXIT, reason, metadata=metadata)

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


@dataclass(frozen=True)
class VectorSignals:
    """Position-independent long entries / exits for the vectorised fast path.

    A strategy returns these from an optional ``vector_signals(prepared_bars)`` method (or
    ``None`` when its current params need the event loop). ``entries`` / ``exits`` are
    boolean Series on the prepared bars' index; they must say exactly what ``on_bar`` would
    do: enter long on an entry bar while flat, exit on an exit bar while long.
    """

    entries: pd.Series
    exits: pd.Series
    entry_reason: str = ""
    exit_reason: str = ""


class Strategy[P: Params](Plugin[P]):
    """A trading strategy. One file per strategy in ``backtestlab/strategies/`` (or a YAML
    rule file there; see ``docs/strategies.md``).

    Lifecycle per instrument:

    1. ``prepare_frames(frames)`` once (default: ``prepare(frames.primary)``): add
       vectorised, causal feature columns to the primary bars.
    2. ``on_init(ctx)`` once, before the first bar.
    3. ``on_bar(ctx)`` at the close of each bar after warm-up. A signal emitted on bar t is
       filled on bar t+1 or later.
    4. ``on_trade_closed(ctx, trade)`` after each round trip closes.

    Signals are generated on the *signal series* (the instrument the strategy runs on); an
    execution mapper decides what is actually traded (the same stock, its future, or an
    option), so a strategy never names a contract. ``exits()`` declares built-in exit rules
    (stops, targets, trailing, time, indicator and end-of-day exits) the engine applies.
    """

    default_execution: ClassVar[str | Mapping[str, Any]] = "same"
    """What to trade for this strategy's signals unless the run overrides it: ``"same"``,
    ``"future"``, ``"option"`` or a mapping like ``{"type": "option", "strike": "ATM"}``."""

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

    def required_patterns(self) -> tuple[PatternRequirement, ...]:
        """Pattern detectors the engine runs up front; read events with ``ctx.patterns()``."""
        return ()

    def exits(self) -> tuple[ExitRule, ...]:
        """Built-in exit rules applied to every position (see ``backtestlab.core.exits``)."""
        return ()

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        """Return ``bars`` with added feature columns. Features must be causal."""
        return bars

    def prepare_frames(self, frames: FrameSet) -> pd.DataFrame:
        """Like :meth:`prepare` but sees every timeframe; return the primary bars with added
        columns (use ``frames.align`` for higher-timeframe features)."""
        return self.prepare(frames.primary)

    def on_init(self, ctx: StrategyContext) -> None:
        """Called once per instrument before the first bar."""

    @abstractmethod
    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        """Decide at the close of ``ctx.bar``."""

    def on_trade_closed(self, ctx: StrategyContext, trade: Trade) -> None:
        """Called after a position closes (``trade`` is the finished round trip)."""

    def warmup_bars(self) -> int:
        """Bars to skip before ``on_bar`` is first called."""
        return 0


# --------------------------------------------------------------------------- execution models


class CostModel[P: Params](Plugin[P]):
    """Statutory and broker charges for a single fill (brokerage, STT, fees, GST, stamp).

    ``product`` picks the charge profile (equity delivery / intraday, F&O); ``None`` lets the
    model choose from the instrument (equity: delivery). ``settlement`` marks an expiry
    settlement leg (no order is placed, so only exercise STT may apply).
    """

    @abstractmethod
    def costs(
        self,
        fill: Fill,
        instrument: Instrument,
        *,
        is_entry: bool,
        product: Product | None = None,
        settlement: bool = False,
    ) -> CostBreakdown: ...


class SlippageModel[P: Params](Plugin[P]):
    """Moves a reference price against the trader to model spread and impact.

    ``atr`` is the ATR of the last bar CLOSED before the fill (never the fill bar's own range)
    when the model sets ``needs_atr``.
    """

    needs_atr: ClassVar[int] = 0
    """ATR length this model needs (0: none)."""

    @abstractmethod
    def apply(
        self,
        price: float,
        side: OrderSide,
        quantity: int,
        bar: BarRow,
        instrument: Instrument,
        *,
        atr: float | None = None,
    ) -> float:
        """Return the slipped price: >= ``price`` for buys, <= ``price`` for sells."""


FillTiming = Literal["next_bar", "same_bar"]


class FillModel[P: Params](Plugin[P]):
    """Turns an order into a fill on a bar.

    With ``timing = "next_bar"`` the engine offers the bars after the signal bar; with
    ``"same_bar"`` it offers the signal bar itself, after its close (so only its close is a
    fair price for market orders). LIMIT / STOP orders fill if the bar touches their price.
    """

    timing: ClassVar[FillTiming] = "next_bar"

    @abstractmethod
    def fill(self, order: Order, bar: BarRow, instrument: Instrument) -> Fill | None:
        """Return ``None`` if the order does not fill on this bar."""


class PositionSizer[P: Params](Plugin[P]):
    """Decides quantity for an entry signal. Result must be a multiple of ``lot_size``.

    ``price`` is the expected fill price per unit of the traded ``instrument``;
    ``unit_capital`` the capital one unit ties up (the price for cash equity and bought
    options, the margin for futures and written options); ``stop_distance`` the loss per unit
    if the stop is hit (``None`` without a stop); ``lots`` the execution spec's lot count.
    """

    @abstractmethod
    def size(
        self,
        signal: Signal,
        price: float,
        equity: float,
        instrument: Instrument,
        *,
        unit_capital: float | None = None,
        stop_distance: float | None = None,
        lots: int = 1,
    ) -> int: ...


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
