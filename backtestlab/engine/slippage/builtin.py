"""Built-in slippage models."""

from __future__ import annotations

from pydantic import Field

from backtestlab.core.bars import BarRow
from backtestlab.core.enums import OrderSide
from backtestlab.core.interfaces import NoParams, Params, SlippageModel
from backtestlab.core.models import Instrument
from backtestlab.core.registry import register_slippage_model


@register_slippage_model("none")
class NoSlippage(SlippageModel[NoParams]):
    """Fills at the reference price."""

    def apply(
        self, price: float, side: OrderSide, quantity: int, bar: BarRow, instrument: Instrument
    ) -> float:
        return price


class BpsParams(Params):
    bps: float = Field(default=5.0, ge=0, le=1000, description="Basis points against the trade")


@register_slippage_model("fixed_bps")
class FixedBps(SlippageModel[BpsParams]):
    """Moves the price a fixed number of basis points against the trade."""

    params_model = BpsParams

    def apply(
        self, price: float, side: OrderSide, quantity: int, bar: BarRow, instrument: Instrument
    ) -> float:
        return price * (1 + side.sign * self.params.bps / 10_000)
