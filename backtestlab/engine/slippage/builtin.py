"""Built-in slippage models."""

from __future__ import annotations

import math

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
        self,
        price: float,
        side: OrderSide,
        quantity: int,
        bar: BarRow,
        instrument: Instrument,
        *,
        atr: float | None = None,
    ) -> float:
        return price


class BpsParams(Params):
    bps: float = Field(default=5.0, ge=0, le=1000, description="Basis points against the trade")


@register_slippage_model("fixed_bps")
class FixedBps(SlippageModel[BpsParams]):
    """Moves the price a fixed number of basis points against the trade."""

    params_model = BpsParams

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
        return price * (1 + side.sign * self.params.bps / 10_000)


class TicksParams(Params):
    ticks: float = Field(default=1.0, ge=0, le=1000, description="Ticks against the trade")


@register_slippage_model("ticks")
class FixedTicks(SlippageModel[TicksParams]):
    """Moves the price a fixed number of the instrument's ticks against the trade."""

    params_model = TicksParams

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
        return price + side.sign * self.params.ticks * instrument.tick_size


class PctParams(Params):
    pct: float = Field(default=0.05, ge=0, le=10, description="Percent of price against the trade")


@register_slippage_model("pct")
class FixedPct(SlippageModel[PctParams]):
    """Moves the price a fixed percentage against the trade."""

    params_model = PctParams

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
        return price * (1 + side.sign * self.params.pct / 100.0)


class AtrSlipParams(Params):
    fraction: float = Field(default=0.05, ge=0, le=5, description="Fraction of ATR")
    length: int = Field(default=14, ge=1, le=200, description="ATR length")


@register_slippage_model("atr")
class AtrSlippage(SlippageModel[AtrSlipParams]):
    """Moves the price ``fraction`` x ATR against the trade (ATR of the last closed bar)."""

    params_model = AtrSlipParams

    @property
    def needs_atr(self) -> int:  # type: ignore[override]
        return self.params.length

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
        if atr is None or math.isnan(atr):  # no ATR yet (warm-up): no slippage
            return price
        return max(price + side.sign * self.params.fraction * atr, instrument.tick_size)
