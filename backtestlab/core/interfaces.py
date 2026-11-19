"""Plugin interfaces. Every strategy, indicator, pattern, cost/fill model and sizer
implements one of these; the engine only ever talks to these types.

Configurable plugins subclass :class:`Plugin` with a pydantic params model::

    class SmaCrossParams(BaseModel):
        fast: int = 10
        slow: int = 30

    @strategies.register("sma_cross")
    class SmaCross(Strategy[SmaCrossParams]):
        params_model = SmaCrossParams
        ...

    SmaCross.from_config({"fast": 5})  # validated -> SmaCross(SmaCrossParams(fast=5, slow=30))
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Literal, Protocol, Self, cast, runtime_checkable

import pandas as pd
from pydantic import BaseModel, ConfigDict

from backtestlab.core.bars import BarRow, BarView
from backtestlab.core.enums import PriceSource
from backtestlab.core.models import CostBreakdown, Fill, Instrument, Order, Signal
from backtestlab.core.timeframe import Timeframe


class Params(BaseModel):
    """Base for plugin parameter models: immutable, unknown keys rejected."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class NoParams(Params):
    pass


class SourcedParams(Params):
    """Params for anything computed on a selectable price source."""

    source: PriceSource = PriceSource.CLOSE


class Plugin[P: Params](ABC):  # noqa: B024 - abstract via subclasses
    """Base for configurable plugins. ``name`` is set by the registry decorator."""

    name: ClassVar[str] = ""
    params_model: ClassVar[type[Params]] = NoParams

    def __init__(self, params: P | None = None) -> None:
        self.params: P = params if params is not None else cast(P, self.params_model())

    @classmethod
    def from_config(cls, raw: Mapping[str, Any] | None = None) -> Self:
        """Build from untrusted config (YAML/JSON/API), validating params."""
        return cls(cast(P, cls.params_model.model_validate(dict(raw or {}))))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.params!r})"


# --------------------------------------------------------------------------- indicators


class Indicator[P: Params](Plugin[P]):
    """Vectorised, causal indicator: output at bar t uses only bars <= t."""

    @abstractmethod
    def compute(self, bars: pd.DataFrame) -> pd.Series | pd.DataFrame:
        """Return values aligned to ``bars.index``; NaN during warm-up."""

    def warmup_bars(self) -> int:
        """Bars needed before the output is valid."""
        return 0


# --------------------------------------------------------------------------- patterns

PatternKind = Literal["candlestick", "chart"]


class PatternDetector[P: Params](Plugin[P]):
    """Causal pattern detector.

    ``detect`` returns an int8 series aligned to ``bars.index``: +1 bullish, -1 bearish, 0 none.
    A pattern is reported on the bar where it is *confirmed*, never on an earlier bar.
    """

    kind: ClassVar[PatternKind] = "candlestick"

    @abstractmethod
    def detect(self, bars: pd.DataFrame) -> pd.Series: ...


# --------------------------------------------------------------------------- strategies


@dataclass(slots=True)
class StrategyContext:
    """What a strategy knows besides its own bars. The engine owns and updates it."""

    instrument: Instrument
    timeframe: Timeframe
    position: int = 0
    """Signed open quantity (+ long, - short, 0 flat)."""
    state: dict[str, Any] = field(default_factory=dict)
    """Scratch space a strategy may use between bars."""


class Strategy[P: Params](Plugin[P]):
    """A trading strategy. One file per strategy in ``backtestlab/strategies/``.

    Lifecycle per instrument: ``prepare`` once (vectorised features), then ``on_bar`` for each
    bar. A signal emitted on bar t is filled by the fill model on bar t+1 or later.
    """

    @abstractmethod
    def prepare(self, bars: pd.DataFrame, ctx: StrategyContext) -> pd.DataFrame:
        """Return ``bars`` with added feature columns. Features must be causal."""

    @abstractmethod
    def on_bar(self, view: BarView, ctx: StrategyContext) -> Sequence[Signal]:
        """Decide at the close of the current bar. ``view`` cannot reach future bars."""

    def warmup_bars(self) -> int:
        """Bars to skip before ``on_bar`` is first called."""
        return 0


# --------------------------------------------------------------------------- execution models


class CostModel[P: Params](Plugin[P]):
    """Charges for a single fill (brokerage, taxes, fees, slippage)."""

    @abstractmethod
    def costs(self, fill: Fill, instrument: Instrument, *, is_entry: bool) -> CostBreakdown: ...


class FillModel[P: Params](Plugin[P]):
    """Turns an order into a fill on the given bar, which is always after the signal bar."""

    @abstractmethod
    def fill(self, order: Order, bar: BarRow, instrument: Instrument) -> Fill | None:
        """Return ``None`` if the order does not fill on this bar."""


class PositionSizer[P: Params](Plugin[P]):
    """Decides quantity for an entry signal. Result must be a multiple of ``lot_size``."""

    @abstractmethod
    def size(self, signal: Signal, price: float, equity: float, instrument: Instrument) -> int: ...


# --------------------------------------------------------------------------- data access


@runtime_checkable
class DataSource(Protocol):
    """Where raw candles come from (Kite, CSV, a vendor). Returns a valid bar frame."""

    name: str

    def fetch(
        self, instrument: Instrument, timeframe: Timeframe, start: datetime, end: datetime
    ) -> pd.DataFrame: ...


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
