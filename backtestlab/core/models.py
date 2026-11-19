"""Immutable domain models. No dependency on Kite, the database, or the web layer."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from backtestlab.core.enums import (
    Exchange,
    ExitReason,
    OptionType,
    OrderType,
    Segment,
    Side,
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
            raise ValueError(f"Equity {self.tradingsymbol} cannot have expiry/strike/option_type")
        return self


class Signal(DomainModel):
    """A strategy's intent at the close of bar ``timestamp``. Fill happens on a later bar."""

    timestamp: ISTDatetime
    symbol: str
    side: Side
    intent: SignalIntent = SignalIntent.ENTRY
    strength: float = Field(default=1.0, ge=0.0, le=1.0)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)
    tag: str = ""
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_brackets(self) -> Self:
        if self.intent is SignalIntent.ENTRY and self.stop_loss and self.take_profit:
            long = self.side is Side.BUY
            if long and not self.stop_loss < self.take_profit:
                raise ValueError("Long signal needs stop_loss < take_profit")
            if not long and not self.stop_loss > self.take_profit:
                raise ValueError("Short signal needs stop_loss > take_profit")
        return self


class Order(DomainModel):
    order_id: str
    created_at: ISTDatetime
    symbol: str
    side: Side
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
    symbol: str
    side: Side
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
    slippage: float = Field(default=0.0, ge=0)

    @property
    def total(self) -> float:
        return (
            self.brokerage
            + self.stt
            + self.exchange_txn
            + self.sebi
            + self.stamp_duty
            + self.gst
            + self.slippage
        )

    def __add__(self, other: CostBreakdown) -> CostBreakdown:
        fields = type(self).model_fields
        return CostBreakdown(**{f: getattr(self, f) + getattr(other, f) for f in fields})


class Trade(DomainModel):
    """A closed round trip. ``side`` is the entry side (BUY = long, SELL = short)."""

    trade_id: str
    symbol: str
    segment: Segment
    timeframe: Timeframe
    strategy: str
    side: Side
    quantity: int = Field(gt=0)
    entry_time: ISTDatetime
    entry_price: float = Field(gt=0)
    exit_time: ISTDatetime
    exit_price: float = Field(gt=0)
    costs: CostBreakdown = Field(default_factory=CostBreakdown)
    exit_reason: ExitReason
    outcome: TradeOutcome
    bars_held: int = Field(ge=0)
    tag: str = ""

    @property
    def gross_pnl(self) -> float:
        return self.side.sign * (self.exit_price - self.entry_price) * self.quantity

    @property
    def net_pnl(self) -> float:
        return self.gross_pnl - self.costs.total

    @property
    def return_pct(self) -> float:
        """Net P&L as a percentage of entry notional."""
        return 100.0 * self.net_pnl / (self.entry_price * self.quantity)

    @model_validator(mode="after")
    def _check_times(self) -> Self:
        if self.exit_time < self.entry_time:
            raise ValueError("exit_time is before entry_time")
        return self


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
    fill_model: str = "next_open"
    fill_params: dict[str, JsonValue] = Field(default_factory=dict)
    sizer: str = "fixed_fraction"
    sizer_params: dict[str, JsonValue] = Field(default_factory=dict)
    breakeven_band: float = Field(default=0.0, ge=0)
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
