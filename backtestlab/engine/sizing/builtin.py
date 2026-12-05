"""Built-in position sizers. Each returns a whole number of lots (``lot_size`` units; 1 for
cash equity). The engine then trims the quantity to the free capital and the per-symbol cap.

* ``fixed_qty``     - ``qty`` units (rounded down to lots).
* ``fixed_capital`` - as many units as ``amount`` rupees of capital buys.
* ``pct_equity``    - ``pct`` % of current equity (default 100: all in).
* ``fixed_risk``    - lose ``risk_pct`` % of equity if the stop is hit:
                      ``qty = equity x risk_pct% / stop_distance`` (needs a stop).
* ``lots``          - ``lots`` lots (default: the execution spec's ``lots``), for F&O.

"Capital" per unit is ``unit_capital``: the price for cash equity and bought options, the
margin for futures and written options.
"""

from __future__ import annotations

import math

from pydantic import Field

from backtestlab.core.interfaces import Params, PositionSizer
from backtestlab.core.models import Instrument, Signal
from backtestlab.core.registry import register_sizer


def to_lots(units: float, instrument: Instrument) -> int:
    """Round ``units`` down to a whole number of lots (0 if under one lot)."""
    if not math.isfinite(units) or units <= 0:
        return 0
    lots = math.floor(units / instrument.lot_size + 1e-9)
    return lots * instrument.lot_size


def _capital(price: float, unit_capital: float | None) -> float:
    return unit_capital if unit_capital is not None and unit_capital > 0 else price


class FixedQtyParams(Params):
    qty: int = Field(default=1, ge=1, description="Units per trade (rounded down to lots)")


@register_sizer("fixed_qty")
class FixedQty(PositionSizer[FixedQtyParams]):
    """A fixed number of units per trade."""

    params_model = FixedQtyParams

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
    ) -> int:
        return to_lots(self.params.qty, instrument)


class FixedCapitalParams(Params):
    amount: float = Field(default=100_000.0, gt=0, description="Rupees of capital per trade")


@register_sizer("fixed_capital")
class FixedCapital(PositionSizer[FixedCapitalParams]):
    """As many units as a fixed rupee amount of capital buys."""

    params_model = FixedCapitalParams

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
    ) -> int:
        return to_lots(self.params.amount / _capital(price, unit_capital), instrument)


class PctEquityParams(Params):
    pct: float = Field(default=100.0, gt=0, le=1000, description="Percent of equity per trade")


@register_sizer("pct_equity")
class PctEquity(PositionSizer[PctEquityParams]):
    """A percentage of current equity per trade (100: all in)."""

    params_model = PctEquityParams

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
    ) -> int:
        budget = max(equity, 0.0) * self.params.pct / 100.0
        return to_lots(budget / _capital(price, unit_capital), instrument)


class FixedRiskParams(Params):
    risk_pct: float = Field(default=1.0, gt=0, le=100, description="Equity % lost at the stop")
    no_stop: str = Field(
        default="skip", pattern="^(skip|pct_equity)$", description="Without a stop: skip|pct_equity"
    )
    fallback_pct: float = Field(default=10.0, gt=0, le=100, description="pct_equity fallback %")


@register_sizer("fixed_risk")
class FixedRisk(PositionSizer[FixedRiskParams]):
    """Risk a fixed percentage of equity per trade, using the stop distance."""

    params_model = FixedRiskParams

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
    ) -> int:
        if stop_distance is None or stop_distance <= 0:
            if self.params.no_stop == "skip":
                return 0
            budget = max(equity, 0.0) * self.params.fallback_pct / 100.0
            return to_lots(budget / _capital(price, unit_capital), instrument)
        risk = max(equity, 0.0) * self.params.risk_pct / 100.0
        return to_lots(risk / stop_distance, instrument)


class LotsParams(Params):
    lots: int | None = Field(default=None, ge=1, description="Lots per trade (default: spec)")


@register_sizer("lots")
class Lots(PositionSizer[LotsParams]):
    """A fixed number of lots per trade (F&O)."""

    params_model = LotsParams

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
    ) -> int:
        return (self.params.lots or lots) * instrument.lot_size


__all__ = ["FixedCapital", "FixedQty", "FixedRisk", "Lots", "PctEquity", "to_lots"]
