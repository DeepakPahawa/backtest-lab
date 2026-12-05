"""Built-in fill models.

* ``next_open`` (default): a market order decided at bar t's close fills at bar t+1's open.
* ``same_close``: a market order fills at the close of the bar that decided it. Optimistic
  (you rarely trade the exact close you computed on), useful for comparing with other tools.

LIMIT and STOP orders fill if a bar after the signal bar touches their price, at that price,
or at the open when the bar gaps through it::

    buy LIMIT L : open <= L -> open;  low  <= L -> L
    buy STOP  S : open >= S -> open;  high >= S -> S
    sell LIMIT L: open >= L -> open;  high >= L -> L
    sell STOP  S: open <= S -> open;  low  <= S -> S
"""

from __future__ import annotations

from typing import ClassVar

from backtestlab.core.bars import BarRow
from backtestlab.core.enums import OrderSide, OrderType
from backtestlab.core.interfaces import FillModel, FillTiming, NoParams
from backtestlab.core.models import Fill, Instrument, Order
from backtestlab.core.registry import register_fill_model


def touch_price(order: Order, bar: BarRow) -> float | None:
    """Where a LIMIT / STOP order fills on ``bar`` (``None``: not touched)."""
    buy = order.side is OrderSide.BUY
    if order.order_type is OrderType.LIMIT:
        level = order.limit_price
        assert level is not None
        if buy:
            return bar.open if bar.open <= level else (level if bar.low <= level else None)
        return bar.open if bar.open >= level else (level if bar.high >= level else None)
    if order.order_type is OrderType.STOP:
        level = order.stop_price
        assert level is not None
        if buy:
            return bar.open if bar.open >= level else (level if bar.high >= level else None)
        return bar.open if bar.open <= level else (level if bar.low <= level else None)
    return None


def _fill(order: Order, bar: BarRow, price: float) -> Fill:
    return Fill(
        order_id=order.order_id,
        timestamp=bar.timestamp,
        instrument=order.instrument,
        side=order.side,
        quantity=order.quantity,
        price=price,
    )


class _TouchFill(FillModel[NoParams]):
    market_column: ClassVar[str] = "open"

    def fill(self, order: Order, bar: BarRow, instrument: Instrument) -> Fill | None:
        if order.order_type is OrderType.MARKET:
            return _fill(order, bar, float(getattr(bar, self.market_column)))
        price = touch_price(order, bar)
        return None if price is None else _fill(order, bar, price)


@register_fill_model("next_open")
class NextOpen(_TouchFill):
    """Market orders fill at the next bar's open; limit/stop orders when touched."""

    timing: ClassVar[FillTiming] = "next_bar"
    market_column: ClassVar[str] = "open"


@register_fill_model("same_close")
class SameClose(_TouchFill):
    """Market orders fill at the signal bar's close (optimistic); limit/stop when touched."""

    timing: ClassVar[FillTiming] = "same_bar"
    market_column: ClassVar[str] = "close"


__all__ = ["NextOpen", "SameClose", "touch_price"]
