"""Futures and options contract selection from the stored instrument history.

Futures
    ``near`` / ``next`` / ``far`` pick the 1st / 2nd / 3rd live contract on a date, after the
    roll rule: with ``RollPolicy(days_before_expiry=N)`` a contract is dropped during the last
    N trading sessions of its life (N=0 holds it through expiry day). ``continuous`` is the
    same pick, published under the ``{UNDERLYING}-CONT`` store identity, and
    :func:`roll_schedule` lays out which contract is held when over a date range, with the
    cost charged at each roll.

Options
    Expiries are ``weekly`` (every listed expiry, nearest first) or ``monthly`` (the last
    expiry of each calendar month). Strikes are chosen relative to the underlying price:
    ``ATM`` is the listed strike nearest to it, ``ATM+N`` / ``ATM-N`` the Nth listed strike
    above / below (by strike, for CE and PE alike). Delta-based selection can slot in as
    another strike selector later.

Lot and tick sizes always come from the record valid on the trade date
(:meth:`InstrumentMaster.attrs_on`).
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from backtestlab.core.enums import Exchange, OptionType, Segment
from backtestlab.core.models import Instrument
from backtestlab.data.calendar import TradingCalendar, load_calendar
from backtestlab.data.instruments import InstrumentMaster


class DerivativesError(LookupError):
    pass


class FuturesExpiry(StrEnum):
    NEAR = "near"
    NEXT = "next"
    FAR = "far"
    CONTINUOUS = "continuous"

    @property
    def position(self) -> int:
        return {"near": 0, "next": 1, "far": 2, "continuous": 0}[self.value]


class OptionExpiry(StrEnum):
    WEEKLY = "weekly"
    MONTHLY = "monthly"


# --------------------------------------------------------------------------- futures


@dataclass(frozen=True)
class RollPolicy:
    days_before_expiry: int = 0
    """Leave a contract this many trading sessions before expiry (0: hold through expiry)."""
    cost_bps: float = 0.0
    """Cost per roll, in basis points of notional per leg (close old + open new = 2 legs)."""

    def __post_init__(self) -> None:
        if self.days_before_expiry < 0 or self.cost_bps < 0:
            raise ValueError("days_before_expiry and cost_bps must be >= 0")

    def in_roll_window(
        self, expiry: date, on: date, calendar: TradingCalendar | None = None
    ) -> bool:
        """Whether ``on`` falls in the last ``days_before_expiry`` sessions up to ``expiry``."""
        if self.days_before_expiry == 0 or on > expiry:
            return on > expiry
        remaining = len((calendar or load_calendar()).sessions(on, expiry))
        return remaining <= self.days_before_expiry

    def roll_cost(self, price: float, quantity: int) -> float:
        """Rupee cost of one roll of ``quantity`` units at ``price``."""
        return 2 * price * quantity * self.cost_bps / 10_000


def pick_future(
    contracts: Sequence[Instrument],
    on: date,
    which: FuturesExpiry | str = FuturesExpiry.NEAR,
    policy: RollPolicy | None = None,
    calendar: TradingCalendar | None = None,
) -> Instrument:
    """The ``which`` contract on ``on`` among ``contracts``, after the roll rule."""
    which = FuturesExpiry(which)
    policy = policy or RollPolicy()
    live = sorted(
        (
            c
            for c in contracts
            if c.expiry is not None and not policy.in_roll_window(c.expiry, on, calendar)
        ),
        key=lambda c: c.expiry or date.max,
    )
    if len(live) <= which.position:
        have = ", ".join(str(c.expiry) for c in live) or "none"
        name = contracts[0].underlying if contracts else "?"
        raise DerivativesError(
            f"No {which.value} future on {name} for {on} (live expiries: {have})"
        )
    return live[which.position]


@dataclass(frozen=True)
class RollSegment:
    contract: Instrument
    start: date
    end: date


@dataclass(frozen=True)
class RollEvent:
    on: date
    """Session on which the position moves (at the close) to ``to_contract``."""
    from_contract: Instrument
    to_contract: Instrument
    cost_bps: float

    def cost(self, price: float, quantity: int) -> float:
        return 2 * price * quantity * self.cost_bps / 10_000


@dataclass
class RollSchedule:
    segments: list[RollSegment] = field(default_factory=list)
    rolls: list[RollEvent] = field(default_factory=list)
    gaps: list[date] = field(default_factory=list)
    """Sessions with no eligible contract in the stored history."""

    def contract_on(self, on: date) -> Instrument | None:
        for s in self.segments:
            if s.start <= on <= s.end:
                return s.contract
        return None


def roll_schedule(
    contracts: Sequence[Instrument],
    start: date,
    end: date,
    *,
    which: FuturesExpiry | str = FuturesExpiry.NEAR,
    policy: RollPolicy | None = None,
    calendar: TradingCalendar | None = None,
) -> RollSchedule:
    """Which contract a ``which`` series holds on each session in ``[start, end]``.

    ``contracts`` should include expired ones (``InstrumentMaster.all_contracts``); sessions
    for which none is known are reported in ``gaps`` rather than guessed."""
    cal = calendar or load_calendar()
    policy = policy or RollPolicy()
    out = RollSchedule()
    current: Instrument | None = None
    seg_start: date | None = None
    prev_day: date | None = None
    for day in cal.sessions(start, end):
        try:
            c = pick_future(contracts, day, which, policy, cal)
        except DerivativesError:
            out.gaps.append(day)
            c = None
        if c != current:
            if current is not None and seg_start is not None and prev_day is not None:
                out.segments.append(RollSegment(current, seg_start, prev_day))
                if c is not None:
                    out.rolls.append(RollEvent(prev_day, current, c, policy.cost_bps))
            current, seg_start = c, day
        prev_day = day
    if current is not None and seg_start is not None and prev_day is not None:
        out.segments.append(RollSegment(current, seg_start, prev_day))
    return out


def next_roll(
    contract: Instrument, policy: RollPolicy, calendar: TradingCalendar | None = None
) -> date | None:
    """Last session ``contract`` is held under ``policy`` (the roll happens at its close)."""
    if contract.expiry is None:
        return None
    cal = calendar or load_calendar()
    if policy.days_before_expiry == 0:
        return contract.expiry
    sessions = cal.sessions(date(contract.expiry.year - 1, 1, 1), contract.expiry)
    idx = len(sessions) - policy.days_before_expiry - 1
    return sessions[idx] if idx >= 0 else None


# --------------------------------------------------------------------------- options


def monthly_expiries(expiries: Iterable[date]) -> list[date]:
    """The last listed expiry in each calendar month."""
    last: dict[tuple[int, int], date] = {}
    for d in sorted(set(expiries)):
        last[(d.year, d.month)] = d
    return sorted(last.values())


def pick_expiry(
    expiries: Iterable[date],
    kind: OptionExpiry | str = OptionExpiry.WEEKLY,
    offset: int = 0,
) -> date:
    """The ``offset``-th (0 = nearest) weekly or monthly expiry."""
    kind = OptionExpiry(kind)
    all_ = sorted(set(expiries))
    pool = all_ if kind is OptionExpiry.WEEKLY else monthly_expiries(all_)
    if offset < 0 or offset >= len(pool):
        raise DerivativesError(
            f"No {kind.value} expiry #{offset} (have: {', '.join(map(str, pool)) or 'none'})"
        )
    return pool[offset]


def has_weekly_series(expiries: Iterable[date]) -> bool:
    all_ = sorted(set(expiries))
    return len(all_) > len(monthly_expiries(all_))


_OFFSET = re.compile(r"^ATM\s*(?:([+-])\s*(\d+))?$")


def parse_strike_offset(value: str | int) -> int:
    """``"ATM"`` -> 0, ``"ATM+2"`` -> 2, ``"ATM-1"`` -> -1, ``3`` -> 3."""
    if isinstance(value, int):
        return value
    m = _OFFSET.match(str(value).strip().upper())
    if not m:
        try:
            return int(str(value))
        except ValueError:
            raise ValueError(f"Bad strike {value!r}; use ATM, ATM+N, ATM-N or an integer") from None
    sign, n = m.groups()
    return 0 if n is None else (int(n) if sign == "+" else -int(n))


def atm_index(strikes: Sequence[float], spot: float) -> int:
    """Index of the listed strike nearest ``spot`` (ties go to the lower strike)."""
    if not strikes:
        raise DerivativesError("No strikes listed")
    i = bisect_left(strikes, spot)
    if i == 0:
        return 0
    if i == len(strikes):
        return len(strikes) - 1
    return i if strikes[i] - spot < spot - strikes[i - 1] else i - 1


@dataclass(frozen=True)
class OptionPick:
    contract: Instrument
    offset: int
    atm_strike: float
    spot: float


def pick_options(
    chain: Sequence[Instrument],
    spot: float,
    *,
    expiry: OptionExpiry | str = OptionExpiry.WEEKLY,
    expiry_offset: int = 0,
    strikes: Sequence[str | int] = ("ATM",),
    option_types: Sequence[OptionType | str] = (OptionType.CE,),
) -> tuple[list[OptionPick], list[str]]:
    """Select contracts from a live option chain. Returns picks and notes (strikes that fall
    off the listed ladder, a ``weekly`` request on an underlying with only monthlies)."""
    notes: list[str] = []
    expiries = [c.expiry for c in chain if c.expiry]
    exp = pick_expiry(expiries, expiry, expiry_offset)
    name = chain[0].underlying if chain else "?"
    if OptionExpiry(expiry) is OptionExpiry.WEEKLY and not has_weekly_series(expiries):
        notes.append(f"{name} has no weekly expiries listed; using the nearest ({exp}, monthly)")
    at_exp = [c for c in chain if c.expiry == exp]
    ladder = sorted({c.strike for c in at_exp if c.strike is not None})
    atm = atm_index(ladder, spot)
    by_key = {(c.strike, c.option_type): c for c in at_exp}
    picks: list[OptionPick] = []
    for s in strikes:
        off = parse_strike_offset(s)
        i = atm + off
        if not 0 <= i < len(ladder):
            notes.append(f"{name} {exp}: ATM{off:+d} is outside the listed strikes")
            continue
        for t in option_types:
            ot = OptionType(str(t).upper())
            c = by_key.get((ladder[i], ot))
            if c is None:
                notes.append(f"{name} {exp}: no {ladder[i]:g} {ot.value} listed")
                continue
            picks.append(OptionPick(c, off, ladder[atm], spot))
    return picks, notes


# --------------------------------------------------------------------------- master glue


def derivative_exchange(exchange: Exchange) -> Exchange:
    """Where an underlying's derivatives trade: NSE -> NFO, BSE -> BFO."""
    return {Exchange.NSE: Exchange.NFO, Exchange.BSE: Exchange.BFO}.get(exchange, exchange)


def futures_on(
    master: InstrumentMaster,
    underlying: str,
    on: date,
    *,
    which: FuturesExpiry | str = FuturesExpiry.NEAR,
    policy: RollPolicy | None = None,
    exchange: Exchange = Exchange.NFO,
    calendar: TradingCalendar | None = None,
) -> Instrument:
    contracts = master.contracts_on(underlying, Segment.FUTURES, on, exchange)
    if not contracts:
        raise DerivativesError(f"No {exchange.value} futures on {underlying} live on {on}")
    return pick_future(contracts, on, which, policy, calendar)
