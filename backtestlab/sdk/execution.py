"""Execution mapping: a strategy signals on a *signal series*; a mapper decides WHAT to trade.

* ``same``   - the signal instrument itself (a stock, an index future series, ...).
* ``future`` - its ``near`` / ``next`` / ``far`` future live on the entry date (with the
  roll rule ``roll_days_before_expiry``), same direction as the signal.
* ``option`` - an option chosen by rule on the entry date: ``strike`` (``ATM``, ``ATM+1``,
  ``ATM-2``), ``expiry`` (``weekly`` / ``monthly``, ``expiry_offset``). With
  ``option_side: buy`` (default) a long signal buys a CE and a short signal buys a PE; with
  ``sell`` a long signal writes a PE and a short signal writes a CE.

So any strategy runs on any segment without code changes::

    backtestlab strategy run sma_crossover RELIANCE --execute future
    backtestlab strategy run sma_crossover NIFTY --execute option --strike ATM --expiry weekly

Stops, targets and every other exit are still evaluated on the signal series; only fills
and P&L come from the traded contract.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from backtestlab.core.enums import OptionType, Side
from backtestlab.core.models import Instrument, Signal


class ExecutionError(LookupError):
    """No contract could be chosen for a signal."""


class ExecutionSpec(BaseModel):
    """How signals become trades. Parsed from a string (``"option"``) or a mapping."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["same", "future", "option"] = "same"
    lots: int = Field(default=1, ge=1, description="Lots per derivative trade")
    which: Literal["near", "next", "far"] = Field(default="near", description="Future to trade")
    roll_days_before_expiry: int = Field(default=0, ge=0)
    strike: str = Field(default="ATM", description="ATM, ATM+N or ATM-N")
    expiry: Literal["weekly", "monthly"] = "weekly"
    expiry_offset: int = Field(default=0, ge=0)
    option_side: Literal["buy", "sell"] = "buy"

    @classmethod
    def parse(cls, raw: str | Mapping[str, Any] | ExecutionSpec | None) -> ExecutionSpec:
        if raw is None:
            return cls()
        if isinstance(raw, ExecutionSpec):
            return raw
        if isinstance(raw, str):
            return cls.model_validate({"type": raw.strip().lower()})
        return cls.model_validate(dict(raw))

    def describe(self) -> str:
        if self.type == "same":
            return "same instrument"
        if self.type == "future":
            roll = (
                f", roll {self.roll_days_before_expiry} sessions before expiry"
                if self.roll_days_before_expiry
                else ""
            )
            return f"{self.which} future x {self.lots} lot{roll}"
        legs = (
            "CE on long / PE on short"
            if self.option_side == "buy"
            else ("sell PE on long / sell CE on short")
        )
        nth = f" #{self.expiry_offset}" if self.expiry_offset else ""
        return f"{self.strike} {self.expiry}{nth} option ({legs}) x {self.lots} lot"


class ContractResolver(Protocol):
    """Finds derivative contracts on an underlying as of a date."""

    def future(
        self, underlying: Instrument, on: date, which: str, roll_days_before_expiry: int
    ) -> Instrument: ...

    def option_chain(self, underlying: Instrument, on: date) -> Sequence[Instrument]: ...


@dataclass(frozen=True, slots=True)
class Execution:
    """What to trade for one entry signal."""

    instrument: Instrument
    side: Side
    """Side of the position in ``instrument`` (buying a PE on a short signal is LONG)."""
    lots: int = 1
    note: str = ""

    @property
    def derived(self) -> bool:
        return self.instrument.is_derivative


class ExecutionMapper(ABC):
    def __init__(self, spec: ExecutionSpec) -> None:
        self.spec = spec

    @abstractmethod
    def map(
        self,
        signal: Signal,
        underlying: Instrument,
        spot: float,
        on: date,
        resolver: ContractResolver | None,
    ) -> Execution:
        """Choose the contract for an entry ``signal`` filled on ``on`` near price ``spot``."""


class SameInstrumentMapper(ExecutionMapper):
    def map(self, signal, underlying, spot, on, resolver):  # type: ignore[no-untyped-def]
        side = signal.side
        assert side is not None, "only entry signals are mapped"
        return Execution(underlying, side)


def _need(resolver: ContractResolver | None, what: str) -> ContractResolver:
    if resolver is None:
        raise ExecutionError(f"Trading {what} needs an instrument master (contract resolver)")
    return resolver


class FutureMapper(ExecutionMapper):
    def map(self, signal, underlying, spot, on, resolver):  # type: ignore[no-untyped-def]
        side = signal.side
        assert side is not None
        r = _need(resolver, "futures")
        contract = r.future(underlying, on, self.spec.which, self.spec.roll_days_before_expiry)
        return Execution(contract, side, self.spec.lots, f"{self.spec.which} future")


class OptionMapper(ExecutionMapper):
    def map(self, signal, underlying, spot, on, resolver):  # type: ignore[no-untyped-def]
        from backtestlab.data.derivatives import DerivativesError, pick_options

        side = signal.side
        assert side is not None
        chain = _need(resolver, "options").option_chain(underlying, on)
        if not chain:
            raise ExecutionError(f"No options on {underlying.tradingsymbol} live on {on}")
        buy = self.spec.option_side == "buy"
        if buy:
            opt = OptionType.CE if side is Side.LONG else OptionType.PE
        else:
            opt = OptionType.PE if side is Side.LONG else OptionType.CE
        try:
            picks, notes = pick_options(
                chain,
                spot,
                expiry=self.spec.expiry,
                expiry_offset=self.spec.expiry_offset,
                strikes=(self.spec.strike,),
                option_types=(opt,),
            )
        except DerivativesError as exc:
            raise ExecutionError(str(exc)) from exc
        if not picks:
            raise ExecutionError("; ".join(notes) or f"No {self.spec.strike} {opt.value} listed")
        pick = picks[0]
        exec_side = Side.LONG if buy else Side.SHORT
        note = f"{self.spec.strike} {opt.value} (spot {spot:g}, ATM {pick.atm_strike:g})"
        return Execution(pick.contract, exec_side, self.spec.lots, "; ".join([note, *notes]))


MAPPERS: dict[str, type[ExecutionMapper]] = {
    "same": SameInstrumentMapper,
    "future": FutureMapper,
    "option": OptionMapper,
}


def mapper_for(spec: ExecutionSpec | str | Mapping[str, Any] | None) -> ExecutionMapper:
    s = ExecutionSpec.parse(spec)
    return MAPPERS[s.type](s)


# --------------------------------------------------------------------------- master-backed


FNO_UNDERLYING = {
    "NIFTY 50": "NIFTY",
    "NIFTY BANK": "BANKNIFTY",
    "NIFTY FIN SERVICE": "FINNIFTY",
    "NIFTY MID SELECT": "MIDCPNIFTY",
    "NIFTY NEXT 50": "NIFTYNXT50",
    "SENSEX": "SENSEX",
    "BANKEX": "BANKEX",
}


def fno_name(instrument: Instrument) -> str:
    """The F&O underlying name of a signal instrument (``NIFTY 50`` -> ``NIFTY``)."""
    if instrument.underlying:
        return instrument.underlying
    return FNO_UNDERLYING.get(instrument.tradingsymbol.upper(), instrument.tradingsymbol.upper())


class MasterResolver:
    """:class:`ContractResolver` over the stored instrument master."""

    def __init__(self, master: Any, calendar: Any = None) -> None:
        self.master = master
        self.calendar = calendar

    def future(
        self, underlying: Instrument, on: date, which: str, roll_days_before_expiry: int
    ) -> Instrument:
        from backtestlab.data.derivatives import (
            DerivativesError,
            RollPolicy,
            derivative_exchange,
            futures_on,
        )

        try:
            return futures_on(
                self.master,
                fno_name(underlying),
                on,
                which=which,
                policy=RollPolicy(days_before_expiry=roll_days_before_expiry),
                exchange=derivative_exchange(underlying.exchange),
                calendar=self.calendar,
            )
        except DerivativesError as exc:
            raise ExecutionError(str(exc)) from exc

    def option_chain(self, underlying: Instrument, on: date) -> Sequence[Instrument]:
        from backtestlab.core.enums import Segment
        from backtestlab.data.derivatives import derivative_exchange

        return list(
            self.master.contracts_on(
                fno_name(underlying), Segment.OPTIONS, on, derivative_exchange(underlying.exchange)
            )
        )


__all__ = [
    "ContractResolver",
    "Execution",
    "ExecutionError",
    "ExecutionMapper",
    "ExecutionSpec",
    "FutureMapper",
    "MasterResolver",
    "OptionMapper",
    "SameInstrumentMapper",
    "fno_name",
    "mapper_for",
]
