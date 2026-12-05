"""Domain layer: models, enums, plugin interfaces and registries.

Must not import Kite, the database, or any web framework.
"""

from backtestlab.core.bars import BarRow, BarSeries, BarView, price_series, validate_bars
from backtestlab.core.enums import (
    Exchange,
    ExitReason,
    OptionType,
    OrderSide,
    OrderType,
    PriceSource,
    Product,
    RunStatus,
    Segment,
    Side,
    SignalAction,
    SignalIntent,
    TradeOutcome,
)
from backtestlab.core.market import IST, SESSION_CLOSE, SESSION_OPEN, to_ist
from backtestlab.core.models import (
    BacktestConfig,
    BacktestRun,
    Candle,
    CostBreakdown,
    Fill,
    Instrument,
    Order,
    Position,
    Signal,
    Trade,
)
from backtestlab.core.outcome import classify_outcome, success_rate
from backtestlab.core.timeframe import Timeframe

__all__ = [
    "IST",
    "SESSION_CLOSE",
    "SESSION_OPEN",
    "BacktestConfig",
    "BacktestRun",
    "BarRow",
    "BarSeries",
    "BarView",
    "Candle",
    "CostBreakdown",
    "Exchange",
    "ExitReason",
    "Fill",
    "Instrument",
    "OptionType",
    "Order",
    "OrderSide",
    "OrderType",
    "Position",
    "PriceSource",
    "Product",
    "RunStatus",
    "Segment",
    "Side",
    "Signal",
    "SignalAction",
    "SignalIntent",
    "Timeframe",
    "Trade",
    "TradeOutcome",
    "classify_outcome",
    "price_series",
    "success_rate",
    "to_ist",
    "validate_bars",
]
