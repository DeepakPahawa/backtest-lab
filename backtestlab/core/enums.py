"""Domain enumerations: exchanges, segments, timeframes, sides, price sources, outcomes."""

from __future__ import annotations

from enum import StrEnum


class Exchange(StrEnum):
    NSE = "NSE"
    BSE = "BSE"
    NFO = "NFO"
    BFO = "BFO"


class Segment(StrEnum):
    EQUITY = "EQUITY"
    FUTURES = "FUTURES"
    OPTIONS = "OPTIONS"
    INDEX = "INDEX"
    """Non-tradable index (NIFTY 50, SENSEX): data only, used as an underlying or benchmark."""


class OptionType(StrEnum):
    CE = "CE"
    PE = "PE"


class Side(StrEnum):
    """Direction of a position or trade."""

    LONG = "LONG"
    SHORT = "SHORT"

    @property
    def sign(self) -> int:
        return 1 if self is Side.LONG else -1

    @property
    def opposite(self) -> Side:
        return Side.SHORT if self is Side.LONG else Side.LONG

    @property
    def entry_order_side(self) -> OrderSide:
        return OrderSide.BUY if self is Side.LONG else OrderSide.SELL

    @property
    def exit_order_side(self) -> OrderSide:
        return self.entry_order_side.opposite


class OrderSide(StrEnum):
    """Direction of a single order or fill."""

    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is OrderSide.BUY else -1

    @property
    def opposite(self) -> OrderSide:
        return OrderSide.SELL if self is OrderSide.BUY else OrderSide.BUY


class SignalAction(StrEnum):
    ENTER_LONG = "ENTER_LONG"
    ENTER_SHORT = "ENTER_SHORT"
    EXIT = "EXIT"

    @property
    def is_entry(self) -> bool:
        return self is not SignalAction.EXIT

    @property
    def side(self) -> Side | None:
        """Position side an entry opens; ``None`` for EXIT."""
        return {SignalAction.ENTER_LONG: Side.LONG, SignalAction.ENTER_SHORT: Side.SHORT}.get(self)


class SignalIntent(StrEnum):
    """Whether an order opens a new position or closes an existing one."""

    ENTRY = "ENTRY"
    EXIT = "EXIT"


class Product(StrEnum):
    """Zerodha product / charge profile of a position."""

    CNC = "CNC"
    """Cash-and-carry: equity delivery (held overnight)."""
    MIS = "MIS"
    """Margin intraday square-off: equity intraday."""
    NRML = "NRML"
    """Normal: overnight F&O."""


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"


class PriceSource(StrEnum):
    """Which price an indicator is computed on."""

    OPEN = "open"
    HIGH = "high"
    LOW = "low"
    CLOSE = "close"
    HL2 = "hl2"
    HLC3 = "hlc3"
    OHLC4 = "ohlc4"


class TradeOutcome(StrEnum):
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    BREAKEVEN = "BREAKEVEN"


class RunStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ExitReason(StrEnum):
    SIGNAL = "SIGNAL"
    STOP_LOSS = "STOP_LOSS"
    TRAILING_STOP = "TRAILING_STOP"
    TAKE_PROFIT = "TAKE_PROFIT"
    TIME_EXIT = "TIME_EXIT"
    END_OF_DAY = "END_OF_DAY"
    END_OF_DATA = "END_OF_DATA"
    EXPIRY = "EXPIRY"
    ROLLOVER = "ROLLOVER"
    """A futures leg closed to roll into the next contract (the position carries on)."""
