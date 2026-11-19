"""Domain layer: models, enums, plugin interfaces and registries.

Must not import Kite, the database, or any web framework.
"""

from backtestlab.core.bars import BarRow, BarView, price_series, validate_bars
from backtestlab.core.enums import (
    Exchange,
    ExitReason,
    OptionType,
    OrderType,
    PriceSource,
    Segment,
    Side,
    SignalIntent,
    TradeOutcome,
)
from backtestlab.core.market import IST, SESSION_CLOSE, SESSION_OPEN, to_ist
from backtestlab.core.models import (
    BacktestConfig,
    CostBreakdown,
    Fill,
    Instrument,
    Order,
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
    "BarRow",
    "BarView",
    "CostBreakdown",
    "Exchange",
    "ExitReason",
    "Fill",
    "Instrument",
    "OptionType",
    "Order",
    "OrderType",
    "PriceSource",
    "Segment",
    "Side",
    "Signal",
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
