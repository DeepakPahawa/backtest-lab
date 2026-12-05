"""Immutable domain models. No dependency on Kite, the database, or the web layer."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, computed_field, model_validator

from backtestlab.core.enums import (
    Exchange,
    ExitReason,
    OptionType,
    OrderSide,
    OrderType,
    Product,
    RunStatus,
    Segment,
    Side,
    SignalAction,
    SignalIntent,
    TradeOutcome,
)
from backtestlab.core.market import ISTDatetime
from backtestlab.core.timeframe import Timeframe


class DomainModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_enum_values=False)


class Instrument(DomainModel):
    """A tradable contract. ``key`` (``EXCHANGE:SYMBOL``) is its identity across the platform."""

    instrument_token: int
    tradingsymbol: str = Field(min_length=1)
    exchange: Exchange
    segment: Segment
    name: str | None = None
    lot_size: int = Field(default=1, ge=1)
    tick_size: float = Field(default=0.05, gt=0)
    expiry: date | None = None
    strike: float | None = Field(default=None, gt=0)
    option_type: OptionType | None = None
    underlying: str | None = None
    sector: str | None = None
    industry: str | None = None

    @property
    def key(self) -> str:
        return f"{self.exchange.value}:{self.tradingsymbol}"

    @property
    def is_derivative(self) -> bool:
        return self.segment in (Segment.FUTURES, Segment.OPTIONS)

    @property
    def is_tradable(self) -> bool:
        return self.segment is not Segment.INDEX

    @model_validator(mode="after")
    def _check_derivative_fields(self) -> Self:
        if self.segment is Segment.OPTIONS:
            missing = [f for f in ("expiry", "strike", "option_type") if getattr(self, f) is None]
            if missing:
                raise ValueError(f"Option {self.tradingsymbol} is missing {', '.join(missing)}")
        elif self.segment is Segment.FUTURES:
            if self.expiry is None:
                raise ValueError(f"Future {self.tradingsymbol} is missing expiry")
            if self.strike is not None or self.option_type is not None:
                raise ValueError(f"Future {self.tradingsymbol} cannot have strike/option_type")
        elif any(v is not None for v in (self.expiry, self.strike, self.option_type)):
            kind = self.segment.value.capitalize()
            raise ValueError(f"{kind} {self.tradingsymbol} cannot have expiry/strike/option_type")
        return self


class Candle(DomainModel):
    """One OHLCV bar. ``timestamp`` is the bar's open time in IST.

    Bulk data lives in bar frames (see :mod:`backtestlab.core.bars`); this model is for single
    bars crossing an API boundary.
    """

    timestamp: ISTDatetime
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float = Field(default=0.0, ge=0)
    oi: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_range(self) -> Self:
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise ValueError("Candle needs low <= open, close <= high")
        return self


class Signal(DomainModel):
    """A strategy's decision at the close of bar ``timestamp``. It fills on a later bar.

    ``instrument`` is the instrument key (``EXCHANGE:SYMBOL``). ``stop_loss`` and ``target``
    are absolute prices and only meaningful on entries.
    """

    timestamp: ISTDatetime
    instrument: str = Field(min_length=1)
    action: SignalAction
    reason: str = ""
    stop_loss: float | None = Field(default=None, gt=0)
    target: float | None = Field(default=None, gt=0)
    strength: float = Field(default=1.0, ge=0.0, le=1.0)
    """Ranks competing entries in portfolio mode (higher first)."""
    order_type: OrderType = OrderType.MARKET
    """Entry order type: MARKET, or a LIMIT / STOP at ``price`` (filled if touched)."""
    price: float | None = Field(default=None, gt=0)
    """Limit or stop-entry price (signal-series terms) for LIMIT / STOP entries."""
    valid_bars: int = Field(default=1, ge=1)
    """How many bars a LIMIT / STOP entry stays working before it is cancelled."""
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @property
    def side(self) -> Side | None:
        return self.action.side

    @model_validator(mode="after")
    def _check_brackets(self) -> Self:
        if self.order_type is not OrderType.MARKET and self.price is None:
            raise ValueError(f"{self.order_type.value} entry needs price")
        if self.action is SignalAction.EXIT and self.order_type is not OrderType.MARKET:
            raise ValueError("EXIT signals are market orders")
        if self.action is SignalAction.EXIT:
            if self.stop_loss is not None or self.target is not None:
                raise ValueError("EXIT signals cannot carry stop_loss/target")
        elif self.stop_loss is not None and self.target is not None:
            if self.action is SignalAction.ENTER_LONG and not self.stop_loss < self.target:
                raise ValueError("Long signal needs stop_loss < target")
            if self.action is SignalAction.ENTER_SHORT and not self.stop_loss > self.target:
                raise ValueError("Short signal needs stop_loss > target")
        return self


class Order(DomainModel):
    order_id: str
    created_at: ISTDatetime
    instrument: str
    side: OrderSide
    quantity: int = Field(gt=0)
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = Field(default=None, gt=0)
    stop_price: float | None = Field(default=None, gt=0)
    intent: SignalIntent = SignalIntent.ENTRY
    tag: str = ""

    @model_validator(mode="after")
    def _check_prices(self) -> Self:
        if self.order_type is OrderType.LIMIT and self.limit_price is None:
            raise ValueError("LIMIT order needs limit_price")
        if self.order_type is OrderType.STOP and self.stop_price is None:
            raise ValueError("STOP order needs stop_price")
        return self


class Fill(DomainModel):
    order_id: str
    timestamp: ISTDatetime
    instrument: str
    side: OrderSide
    quantity: int = Field(gt=0)
    price: float = Field(gt=0)

    @property
    def turnover(self) -> float:
        return self.quantity * self.price


class CostBreakdown(DomainModel):
    """Transaction charges for one fill, in rupees."""

    brokerage: float = Field(default=0.0, ge=0)
    stt: float = Field(default=0.0, ge=0)
    exchange_txn: float = Field(default=0.0, ge=0)
    sebi: float = Field(default=0.0, ge=0)
    stamp_duty: float = Field(default=0.0, ge=0)
    gst: float = Field(default=0.0, ge=0)
    dp_charges: float = Field(default=0.0, ge=0)
    """Depository charges on a delivery sell (GST on them is in ``gst``)."""
    slippage: float = Field(default=0.0, ge=0)
    """Rupees lost to slippage (fill prices on trades are the unslipped reference prices)."""

    @property
    def charges(self) -> float:
        """Statutory and broker charges (everything except slippage)."""
        return (
            self.brokerage
            + self.stt
            + self.exchange_txn
            + self.sebi
            + self.stamp_duty
            + self.gst
            + self.dp_charges
        )

    @property
    def total(self) -> float:
        return self.charges + self.slippage

    def __add__(self, other: CostBreakdown) -> CostBreakdown:
        fields = type(self).model_fields
        return CostBreakdown(**{f: getattr(self, f) + getattr(other, f) for f in fields})


class Position(DomainModel):
    """An open position. The engine replaces it with an updated copy as bars arrive."""

    instrument: str
    side: Side
    quantity: int = Field(gt=0)
    entry_time: ISTDatetime
    entry_price: float = Field(gt=0)
    stop_loss: float | None = Field(default=None, gt=0)
    target: float | None = Field(default=None, gt=0)
    entry_costs: CostBreakdown = Field(default_factory=CostBreakdown)
    bars_held: int = Field(default=0, ge=0)
    max_favorable_price: float | None = None
    """Best price seen since entry (highest high for longs, lowest low for shorts)."""
    max_adverse_price: float | None = None
    """Worst price seen since entry (lowest low for longs, highest high for shorts)."""
    tag: str = ""

    def unrealized_pnl(self, price: float) -> float:
        """Gross mark-to-market P&L at ``price`` (excludes costs)."""
        return self.side.sign * (price - self.entry_price) * self.quantity

    def on_bar(self, high: float, low: float) -> Position:
        """Copy with ``bars_held`` incremented and excursions updated for one more bar."""
        fav, adv = (high, low) if self.side is Side.LONG else (low, high)
        better, worse = (max, min) if self.side is Side.LONG else (min, max)
        return self.model_copy(
            update={
                "bars_held": self.bars_held + 1,
                "max_favorable_price": better(self.max_favorable_price or fav, fav),
                "max_adverse_price": worse(self.max_adverse_price or adv, adv),
            }
        )


class Trade(DomainModel):
    """A closed round trip.

    ``mae`` / ``mfe`` are the maximum adverse / favourable excursions in rupees for the whole
    quantity, both reported as non-negative magnitudes. ``outcome`` is set by an
    :class:`~backtestlab.core.interfaces.OutcomeClassifier` (``None`` until classified).
    """

    trade_id: str
    instrument: str
    segment: Segment
    timeframe: Timeframe
    strategy: str
    side: Side
    quantity: int = Field(gt=0)
    entry_time: ISTDatetime
    entry_price: float = Field(gt=0)
    exit_time: ISTDatetime
    exit_price: float = Field(ge=0)
    """0 only for an option that expired worthless."""
    costs: CostBreakdown = Field(default_factory=CostBreakdown)
    entry_costs: CostBreakdown = Field(default_factory=CostBreakdown)
    """The entry leg's share of ``costs`` (``costs`` is entry + exit)."""
    product: Product | None = None
    mae: float = Field(default=0.0, ge=0)
    mfe: float = Field(default=0.0, ge=0)
    bars_held: int = Field(ge=0)
    exit_reason: ExitReason
    outcome: TradeOutcome | None = None
    tag: str = ""
    signal_key: str | None = None
    """Instrument key of the signal series (the underlying when a derivative was traded)."""
    initial_risk: float | None = Field(default=None, gt=0)
    """Rupees at risk at entry for the whole quantity, from the initial stop (``None``: no
    stop). For options it uses the delta the engine assumes when sizing."""
    signal_metadata: dict[str, JsonValue] = Field(default_factory=dict)
    """The entry signal's ``metadata`` (e.g. ``pattern`` for pattern strategies)."""

    @property
    def r_multiple(self) -> float | None:
        """Net P&L in units of the initial risk; ``None`` without a stop."""
        return None if not self.initial_risk else self.net_pnl / self.initial_risk

    @property
    def symbol(self) -> str:
        """Tradingsymbol of the signal series (the traded contract when it is unknown)."""
        return (self.signal_key or self.instrument).split(":", 1)[-1]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def gross_pnl(self) -> float:
        return self.side.sign * (self.exit_price - self.entry_price) * self.quantity

    @computed_field  # type: ignore[prop-decorator]
    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.costs.total

    @computed_field  # type: ignore[prop-decorator]
    @property
    def return_pct(self) -> float:
        """Net P&L as a percentage of entry notional."""
        return 100.0 * self.net_pnl / (self.entry_price * self.quantity)

    def with_outcome(self, outcome: TradeOutcome) -> Trade:
        return self.model_copy(update={"outcome": outcome})

    @model_validator(mode="before")
    @classmethod
    def _drop_computed(cls, data: Any) -> Any:
        # Round-trip support: model_dump() includes computed fields; ignore them on input.
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in _TRADE_COMPUTED}
        return data

    @model_validator(mode="after")
    def _check_times(self) -> Self:
        if self.exit_time < self.entry_time:
            raise ValueError("exit_time is before entry_time")
        return self


_TRADE_COMPUTED = frozenset({"gross_pnl", "net_pnl", "return_pct"})


class BacktestConfig(DomainModel):
    """Everything that determines a run's result. Same config + same data = same result."""

    strategy: str
    params: dict[str, JsonValue] = Field(default_factory=dict)
    instruments: tuple[str, ...] = Field(min_length=1)
    timeframe: Timeframe
    start: date
    end: date
    initial_capital: float = Field(default=1_000_000.0, gt=0)
    cost_model: str = "zerodha"
    cost_params: dict[str, JsonValue] = Field(default_factory=dict)
    slippage_model: str = "none"
    slippage_params: dict[str, JsonValue] = Field(default_factory=dict)
    fill_model: str = "next_open"
    fill_params: dict[str, JsonValue] = Field(default_factory=dict)
    sizer: str = "pct_equity"
    sizer_params: dict[str, JsonValue] = Field(default_factory=dict)
    outcome_classifier: str = "net_pnl"
    outcome_params: dict[str, JsonValue] = Field(default_factory=dict)
    h1_last_bar: Literal["separate", "merge"] = "separate"
    """How the 15:15-15:30 1H bar was treated: its own bar (Kite / broker charts) or merged
    into the 14:15 bar. Part of the hash because it changes the primary bars."""
    seed: int = 0

    @model_validator(mode="after")
    def _check_dates(self) -> Self:
        if self.end < self.start:
            raise ValueError("end is before start")
        return self

    def canonical_json(self) -> str:
        """Key-sorted, whitespace-free JSON. Instrument order does not change the hash."""
        data: dict[str, Any] = self.model_dump(mode="json")
        data["instruments"] = sorted(data["instruments"])
        return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def config_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()


class BacktestRun(DomainModel):
    """One execution of a :class:`BacktestConfig`. Trades are stored separately, by ``run_id``."""

    run_id: str
    config: BacktestConfig
    status: RunStatus = RunStatus.PENDING
    created_at: ISTDatetime
    started_at: ISTDatetime | None = None
    finished_at: ISTDatetime | None = None
    strategy_version: str = ""
    code_version: str = ""
    """Git commit or package version that produced the run."""
    trade_count: int = Field(default=0, ge=0)
    metrics: dict[str, JsonValue] = Field(default_factory=dict)
    error: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def config_hash(self) -> str:
        return self.config.config_hash()

    @model_validator(mode="before")
    @classmethod
    def _drop_computed(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k != "config_hash"}
        return data

    @model_validator(mode="after")
    def _check_lifecycle(self) -> Self:
        if self.status is RunStatus.FAILED and not self.error:
            raise ValueError("FAILED run needs an error message")
        if self.status is RunStatus.COMPLETED and self.finished_at is None:
            raise ValueError("COMPLETED run needs finished_at")
        if self.started_at and self.finished_at and self.finished_at < self.started_at:
            raise ValueError("finished_at is before started_at")
        return self

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at is None or self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds()

    def transition(self, status: RunStatus, at: datetime, **changes: Any) -> BacktestRun:
        """Copy in a new lifecycle state, stamping ``started_at`` / ``finished_at``."""
        update: dict[str, Any] = {"status": status, **changes}
        if status is RunStatus.RUNNING:
            update["started_at"] = at
        elif status in (RunStatus.COMPLETED, RunStatus.FAILED):
            update["finished_at"] = at
        return BacktestRun.model_validate(self.model_dump() | update)
