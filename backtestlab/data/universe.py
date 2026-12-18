"""Universes: which instruments a backtest runs on.

A :class:`UniverseSpec` is a composable, serialisable description (YAML/JSON)::

    universe:
      segment: EQUITY            # EQUITY | FUTURES | OPTIONS | INDEX
      exchange: NSE
      include:
        industries: ["Information Technology"]
        indices: ["NIFTY 500"]
        symbols: []
      exclude: { symbols: ["YESBANK"] }
      filters: { min_avg_volume: 100000, min_price: 50 }

:class:`UniverseResolver` turns it into concrete :class:`Instrument` records valid on a date.

How ``include`` composes
    1. The base set is the union of the members of ``include.indices`` on that date (latest
       snapshot on or before it). Without indices it is every classified symbol.
    2. ``industries`` / ``sectors`` / ``macro_sectors`` narrow the base to symbols matching any
       of them. So ``indices: [NIFTY 500]`` + ``industries: [Information Technology]`` is "IT
       stocks in the NIFTY 500".
    3. ``symbols`` are added as-is; ``exclude`` then removes symbols, classes or index members.

Segments
    * ``EQUITY``: the cash-market stocks.
    * ``FUTURES`` / ``OPTIONS``: contracts on those stocks as underlyings (``indices: [NIFTY
      BANK]`` means the bank stocks' futures). For an index's own derivatives, name the
      underlying in ``symbols`` (``BANKNIFTY``, or ``NIFTY BANK``). With no ``include`` at all,
      every underlying with listed contracts. Contract choice: ``futures:`` / ``options:``.
    * ``INDEX``: the index instruments themselves (``indices`` / ``symbols`` by name).

``filters`` use stored daily bars of the underlying stock (``backtestlab data fetch
--interval day``); stocks without bars are skipped, and filters are not applied to index
underlyings.

Plain symbol-list files (``DATA_DIR/universes/NAME.txt`` or the bundled ones) still work as
index names when no constituent snapshot of that name exists.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Protocol, Self

import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backtestlab.core.enums import Exchange, OptionType, Segment
from backtestlab.core.market import IST
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar, load_calendar
from backtestlab.data.derivatives import (
    DerivativesError,
    FuturesExpiry,
    OptionExpiry,
    RollPolicy,
    derivative_exchange,
    next_roll,
    parse_strike_offset,
    pick_future,
    pick_options,
)
from backtestlab.data.instruments import InstrumentMaster
from backtestlab.data.sector_map import (
    INDICES,
    Classification,
    Membership,
    SectorMap,
    canonical_index_name,
    download_index_csv,
    find_index,
    index_key,
    parse_index_csv,
)
from backtestlab.data.store import ParquetStore
from backtestlab.data.timeutil import now_ist

BUNDLED_DIR = Path(__file__).parent / "config" / "universes"

NSE_INDEX_CSV: dict[str, str] = {d.key: d.csv for d in INDICES}


class UnknownUniverseError(LookupError):
    pass


# --------------------------------------------------------------------------- symbol-list files


def _norm(name: str) -> str:
    return index_key(name)


def universe_path(name: str, data_dir: Path) -> Path | None:
    key = _norm(name)
    for d in (data_dir / "universes", BUNDLED_DIR):
        p = d / f"{key}.txt"
        if p.exists():
            return p
    return None


def load_universe(name: str, data_dir: Path, sectors: SectorMap | None = None) -> list[str]:
    """Symbols of a named universe: a symbol-list file (``DATA_DIR/universes/NAME.txt`` or a
    bundled one) first, else the latest stored constituent snapshot of the index in
    ``sectors``. Names match loosely (``NIFTYNEXT50`` == ``NIFTY NEXT 50``)."""
    path = universe_path(name, data_dir)
    if path is None and sectors is not None:
        sectors.ensure_seeded()
        m = sectors.members(name)
        if m is not None and m.symbols:
            return list(m.symbols)
    if path is None:
        known = sorted({p.stem for p in BUNDLED_DIR.glob("*.txt")} | set(NSE_INDEX_CSV))
        hint = (
            ""
            if sectors is not None
            else " (index names need stored constituents: `backtestlab universe sync`)"
        )
        raise UnknownUniverseError(f"Unknown universe {name!r}. Known: {', '.join(known)}{hint}")
    symbols = []
    for line in path.read_text().splitlines():
        sym = line.split("#", 1)[0].strip().upper()
        if sym:
            symbols.append(sym)
    return symbols


def parse_constituents_csv(text: str) -> list[str]:
    return [c.symbol for c in parse_index_csv(text)]


def sync_universe(name: str, data_dir: Path, *, timeout: float = 20.0) -> tuple[Path, int]:
    """Download current index constituents from NSE and save ``DATA_DIR/universes/NAME.txt``."""
    defn = find_index(name)
    if defn is None:
        raise UnknownUniverseError(
            f"No NSE download for {name!r}; known: {', '.join(d.name for d in INDICES)}"
        )
    symbols = [c.symbol for c in download_index_csv(defn, timeout=timeout)]
    out = data_dir / "universes" / f"{defn.key}.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# {defn.name} constituents from NSE\n" + "\n".join(symbols) + "\n")
    return out, len(symbols)


# --------------------------------------------------------------------------- spec


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _str_list(v: Any) -> Any:
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    return v


class Include(_Part):
    indices: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    macro_sectors: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)

    _lists = field_validator("*", mode="before")(_str_list)

    @property
    def classes(self) -> bool:
        return bool(self.industries or self.sectors or self.macro_sectors)

    @property
    def empty(self) -> bool:
        return not (self.indices or self.classes or self.symbols)


class Exclude(_Part):
    symbols: list[str] = Field(default_factory=list)
    indices: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    macro_sectors: list[str] = Field(default_factory=list)

    _lists = field_validator("*", mode="before")(_str_list)


class Filters(_Part):
    min_avg_volume: float | None = Field(default=None, ge=0)
    """Minimum average daily volume (shares) over ``lookback_days`` sessions."""
    min_price: float | None = Field(default=None, ge=0)
    max_price: float | None = Field(default=None, ge=0)
    """Bounds on the last close on or before the resolve date."""
    lookback_days: int = Field(default=20, ge=1)

    @property
    def active(self) -> bool:
        return any(v is not None for v in (self.min_avg_volume, self.min_price, self.max_price))


class FuturesSelection(_Part):
    expiry: FuturesExpiry = FuturesExpiry.NEAR
    roll_days_before_expiry: int = Field(default=0, ge=0)
    roll_cost_bps: float = Field(default=0.0, ge=0)

    @property
    def policy(self) -> RollPolicy:
        return RollPolicy(self.roll_days_before_expiry, self.roll_cost_bps)


class OptionsSelection(_Part):
    expiry: OptionExpiry = OptionExpiry.WEEKLY
    expiry_offset: int = Field(default=0, ge=0)
    """0 = nearest weekly/monthly expiry, 1 = the one after, ..."""
    strikes: list[str | int] = Field(default_factory=lambda: list[str | int](["ATM"]))
    """``ATM``, ``ATM+N``, ``ATM-N`` (Nth listed strike above/below ATM) or plain offsets."""
    option_types: list[OptionType] = Field(default_factory=lambda: [OptionType.CE])
    underlying_price: float | None = Field(default=None, gt=0)
    """Price that defines ATM. Default: the underlying's last stored close on the date."""

    @field_validator("strikes", "option_types", mode="before")
    @classmethod
    def _listify(cls, v: Any) -> Any:
        return _str_list(v)

    @field_validator("strikes")
    @classmethod
    def _check_strikes(cls, v: list[str | int]) -> list[str | int]:
        for s in v:
            parse_strike_offset(s)
        return v


class UniverseSpec(_Part):
    segment: Segment = Segment.EQUITY
    exchange: Exchange = Exchange.NSE
    """Market of the underlyings (NSE or BSE); derivatives resolve on NFO / BFO."""
    include: Include = Field(default_factory=Include)
    exclude: Exclude = Field(default_factory=Exclude)
    filters: Filters = Field(default_factory=Filters)
    futures: FuturesSelection = Field(default_factory=FuturesSelection)
    options: OptionsSelection = Field(default_factory=OptionsSelection)

    @field_validator("segment", "exchange", mode="before")
    @classmethod
    def _upper(cls, v: Any) -> Any:
        v = v.upper() if isinstance(v, str) else v
        return {"NFO": "NSE", "BFO": "BSE"}.get(v, v) if isinstance(v, str) else v

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.segment is Segment.INDEX and self.include.classes:
            raise ValueError("INDEX universes select indices by name; drop industries/sectors")
        if self.segment is Segment.EQUITY and self.include.empty:
            raise ValueError("An EQUITY universe needs include.indices, industries or symbols")
        return self

    # ---------------------------------------------------------------- serialisation

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> UniverseSpec:
        if "universe" in data and len(data) == 1:
            data = data["universe"]
        return cls.model_validate(data)

    @classmethod
    def from_yaml(cls, text: str) -> UniverseSpec:
        return cls.from_dict(yaml.safe_load(text) or {})

    @classmethod
    def load(cls, path: str | Path) -> UniverseSpec:
        """Read a spec file (YAML or JSON), with or without a top-level ``universe:`` key."""
        return cls.from_yaml(Path(path).read_text())

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(mode="json", exclude_defaults=True)
        data.setdefault("segment", self.segment.value)
        data.setdefault("exchange", self.exchange.value)
        return {"universe": data}

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.to_dict(), sort_keys=False)


# --------------------------------------------------------------------------- bars


class BarSource(Protocol):
    def daily(self, instrument: Instrument, start: date, end: date) -> pd.DataFrame: ...

    def last_close(self, instrument: Instrument, on: date) -> float | None: ...


class StoreBars:
    """Daily bars and closes from the Parquet store (falls back to intraday series for the
    last close when no daily bar is stored)."""

    FALLBACK = (Timeframe.D1, Timeframe.H1, Timeframe.M15, Timeframe.M5, Timeframe.M1)

    def __init__(self, store: ParquetStore) -> None:
        self.store = store

    @staticmethod
    def _bounds(start: date, end: date) -> tuple[datetime, datetime]:
        return datetime.combine(start, time(0), IST), datetime.combine(end, time(23, 59), IST)

    def daily(self, instrument: Instrument, start: date, end: date) -> pd.DataFrame:
        return self.store.read(instrument, Timeframe.D1, *self._bounds(start, end))

    def last_close(self, instrument: Instrument, on: date) -> float | None:
        for tf in self.FALLBACK:
            df = self.store.read(instrument, tf, *self._bounds(on - timedelta(days=15), on))
            if not df.empty:
                return float(df["close"].iloc[-1])
        return None


# --------------------------------------------------------------------------- resolution


@dataclass(frozen=True)
class ResolvedInstrument:
    instrument: Instrument
    underlying: str
    detail: dict[str, Any] = field(default_factory=dict)
    """Why this contract: ``roll_on`` for futures; ``spot``, ``atm_strike``, ``offset`` for
    options; ``avg_volume`` / ``close`` when filters ran."""


@dataclass
class ResolvedUniverse:
    spec: UniverseSpec
    on: date
    items: list[ResolvedInstrument] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    """Underlying -> why it produced no instrument."""
    notes: list[str] = field(default_factory=list)

    @property
    def instruments(self) -> list[Instrument]:
        return [i.instrument for i in self.items]

    def __len__(self) -> int:
        return len(self.items)


SpotFn = Callable[[Instrument, date], float | None]


class UniverseResolver:
    def __init__(
        self,
        master: InstrumentMaster,
        sectors: SectorMap,
        *,
        bars: BarSource | None = None,
        spot: SpotFn | None = None,
        data_dir: Path | None = None,
        calendar: TradingCalendar | None = None,
    ) -> None:
        self.master = master
        self.sectors = sectors
        self.bars = bars
        self.spot = spot
        """Extra price lookup for ATM, tried after stored bars (e.g. a live Kite LTP)."""
        self.data_dir = data_dir
        self.calendar = calendar or load_calendar()

    # ---------------------------------------------------------------- entry point

    def resolve(self, spec: UniverseSpec, on: date | None = None) -> ResolvedUniverse:
        on = on or now_ist().date()
        self.sectors.ensure_seeded()
        out = ResolvedUniverse(spec, on)
        if spec.segment is Segment.INDEX:
            self._resolve_indices(spec, on, out)
            return out
        classes = self.sectors.classify_all(on)
        underlyings = self._underlying_symbols(spec, on, out)
        derivative = spec.segment in (Segment.FUTURES, Segment.OPTIONS)
        if derivative and underlyings is None:
            dex = derivative_exchange(spec.exchange)
            excluded = self._excluded(spec, on)
            underlyings = sorted(self.master.underlyings(spec.segment, dex) - excluded)
        assert underlyings is not None
        index_fno = {d.fno for d in INDICES if d.fno}
        for sym in underlyings:
            self._resolve_one(spec, sym, classes.get(sym), sym in index_fno, on, out)
        if spec.filters.active and derivative and any(u in index_fno for u in underlyings):
            out.notes.append("filters are not applied to index underlyings")
        return out

    def _resolve_one(  # noqa: PLR0917 - private helper of resolve()
        self,
        spec: UniverseSpec,
        sym: str,
        cls: Classification | None,
        is_index: bool,
        on: date,
        out: ResolvedUniverse,
    ) -> None:
        derivative = spec.segment in (Segment.FUTURES, Segment.OPTIONS)
        stats: dict[str, float] = {}
        eq: Instrument | None = None
        if not is_index:
            eq = self.master.listed_on(spec.exchange, sym, on)
            if eq is None and not derivative:
                out.skipped[sym] = f"not listed on {spec.exchange.value} on {on}"
                return
            if eq is not None and spec.filters.active:
                reason, stats = self._filter(eq, spec.filters, on)
                if reason:
                    out.skipped[sym] = reason
                    return
            if eq is not None:
                eq = self._classified(eq, cls)
        if spec.segment is Segment.EQUITY:
            assert eq is not None
            out.items.append(ResolvedInstrument(eq, sym, dict(stats)))
        elif spec.segment is Segment.FUTURES:
            self._add_future(spec, sym, cls, on, out)
        else:
            self._add_options(spec, sym, cls, eq, on, out)

    # ---------------------------------------------------------------- symbol sets

    def _members(self, index: str, on: date, out: ResolvedUniverse | None) -> list[str]:
        m: Membership | None = self.sectors.members(index, on)
        if m is None and self.data_dir is not None and universe_path(index, self.data_dir):
            syms = load_universe(index, self.data_dir)
            if out is not None:
                out.notes.append(
                    f"{index}: using the symbol-list file (no dated constituent snapshot)"
                )
            return syms
        if m is None:
            known = ", ".join(d.name for d in INDICES)
            raise UnknownUniverseError(
                f"No constituents for index {index!r}. Load them with `backtestlab universe "
                f"sync` or `universe import`. Known downloads: {known}"
            )
        if out is not None:
            out.notes.extend(m.notes)
        return m.symbols

    def _underlying_symbols(
        self, spec: UniverseSpec, on: date, out: ResolvedUniverse
    ) -> list[str] | None:
        inc = spec.include
        if inc.empty:
            return None
        base: set[str] = set()
        if inc.indices:
            for idx in inc.indices:
                base |= set(self._members(idx, on, out))
        elif inc.classes:
            base = set(self.sectors.classify_all(on))
        if inc.classes:
            base &= self.sectors.symbols_matching(
                industries=inc.industries,
                sectors=inc.sectors,
                macro_sectors=inc.macro_sectors,
                on=on,
            )
        derivative = spec.segment in (Segment.FUTURES, Segment.OPTIONS)
        for s in inc.symbols:
            d = find_index(s) if derivative else None
            base.add(d.fno if d is not None and d.fno else s.strip().upper())
        base -= self._excluded(spec, on)
        return sorted(base)

    def _excluded(self, spec: UniverseSpec, on: date) -> set[str]:
        ex = spec.exclude
        out = {s.strip().upper() for s in ex.symbols}
        for idx in ex.indices:
            out |= set(self._members(idx, on, None))
        if ex.industries or ex.sectors or ex.macro_sectors:
            out |= self.sectors.symbols_matching(
                industries=ex.industries, sectors=ex.sectors, macro_sectors=ex.macro_sectors, on=on
            )
        return out

    # ---------------------------------------------------------------- filters

    def _filter(
        self, inst: Instrument, f: Filters, on: date
    ) -> tuple[str | None, dict[str, float]]:
        if self.bars is None:
            raise ValueError("Universe filters need stored daily bars, but no bar source is set")
        start = on - timedelta(days=f.lookback_days * 2 + 15)
        df = self.bars.daily(inst, start, on).tail(f.lookback_days)
        if df.empty:
            return f"no daily bars on or before {on} (run `backtestlab data fetch`)", {}
        close = float(df["close"].iloc[-1])
        avg_vol = float(df["volume"].mean())
        stats = {"close": close, "avg_volume": avg_vol}
        if f.min_price is not None and close < f.min_price:
            return f"close {close:g} < min_price {f.min_price:g}", stats
        if f.max_price is not None and close > f.max_price:
            return f"close {close:g} > max_price {f.max_price:g}", stats
        if f.min_avg_volume is not None and avg_vol < f.min_avg_volume:
            return f"avg volume {avg_vol:,.0f} < min_avg_volume {f.min_avg_volume:,.0f}", stats
        return None, stats

    # ---------------------------------------------------------------- per segment

    def _resolve_indices(self, spec: UniverseSpec, on: date, out: ResolvedUniverse) -> None:
        excluded = {index_key(canonical_index_name(s)) for s in spec.exclude.symbols}
        excluded |= {index_key(canonical_index_name(s)) for s in spec.exclude.indices}
        names = list(dict.fromkeys([*spec.include.indices, *spec.include.symbols]))
        if not names:
            names = [d.name for d in INDICES]
        for name in names:
            if index_key(canonical_index_name(name)) in excluded:
                continue
            d = find_index(name)
            ts = d.kite_symbol if d is not None else " ".join(name.upper().split())
            inst = self.master.listed_on(spec.exchange, ts, on)
            if inst is None or inst.segment is not Segment.INDEX:
                out.skipped[name] = f"no {spec.exchange.value} index instrument {ts!r} in master"
                continue
            if spec.filters.min_price is not None or spec.filters.max_price is not None:
                reason, _ = self._filter(inst, spec.filters, on)
                if reason:
                    out.skipped[name] = reason
                    continue
            out.items.append(ResolvedInstrument(inst, ts))

    def _classified(self, inst: Instrument, cls: Classification | None) -> Instrument:
        if cls is None:
            return inst
        return inst.model_copy(update={"industry": cls.industry, "sector": cls.sector})

    def _add_future(
        self,
        spec: UniverseSpec,
        sym: str,
        cls: Classification | None,
        on: date,
        out: ResolvedUniverse,
    ) -> None:
        from backtestlab.data.kite_fetcher import continuous_alias

        dex = derivative_exchange(spec.exchange)
        contracts = self.master.contracts_on(sym, Segment.FUTURES, on, dex)
        if not contracts:
            out.skipped[sym] = f"no {dex.value} futures live on {on}"
            return
        sel = spec.futures
        try:
            c = pick_future(contracts, on, sel.expiry, sel.policy, self.calendar)
        except DerivativesError as exc:
            out.skipped[sym] = str(exc)
            return
        detail: dict[str, Any] = {"contract": c.tradingsymbol, "expiry": c.expiry}
        roll = next_roll(c, sel.policy, self.calendar)
        if roll is not None:
            detail["roll_on"] = roll
        if sel.roll_cost_bps:
            detail["roll_cost_bps"] = sel.roll_cost_bps
        inst = continuous_alias(c) if sel.expiry is FuturesExpiry.CONTINUOUS else c
        out.items.append(ResolvedInstrument(self._classified(inst, cls), sym, detail))

    def spot_instrument(self, underlying: str, exchange: Exchange) -> Instrument | None:
        d = next((d for d in INDICES if d.fno == underlying), None)
        ts = d.kite_symbol if d is not None else underlying
        try:
            return self.master.get(exchange, ts, current=False)
        except LookupError:
            return None

    def _spot(self, inst: Instrument | None, on: date) -> float | None:
        if inst is None:
            return None
        price = self.bars.last_close(inst, on) if self.bars is not None else None
        if price is None and self.spot is not None:
            price = self.spot(inst, on)
        return price

    def _add_options(  # noqa: PLR0917 - private helper of resolve()
        self,
        spec: UniverseSpec,
        sym: str,
        cls: Classification | None,
        eq: Instrument | None,
        on: date,
        out: ResolvedUniverse,
    ) -> None:
        dex = derivative_exchange(spec.exchange)
        chain = self.master.contracts_on(sym, Segment.OPTIONS, on, dex)
        if not chain:
            out.skipped[sym] = f"no {dex.value} options live on {on}"
            return
        sel = spec.options
        spot = sel.underlying_price
        if spot is None:
            spot = self._spot(eq or self.spot_instrument(sym, spec.exchange), on)
        if spot is None:
            out.skipped[sym] = (
                f"no underlying price on {on} to find ATM (fetch daily bars or pass --spot)"
            )
            return
        try:
            picks, notes = pick_options(
                chain,
                spot,
                expiry=sel.expiry,
                expiry_offset=sel.expiry_offset,
                strikes=sel.strikes,
                option_types=sel.option_types,
            )
        except DerivativesError as exc:
            out.skipped[sym] = str(exc)
            return
        out.notes.extend(notes)
        for p in picks:
            detail = {"spot": p.spot, "atm_strike": p.atm_strike, "offset": p.offset}
            out.items.append(ResolvedInstrument(self._classified(p.contract, cls), sym, detail))


def resolve_universe(
    spec: UniverseSpec | Mapping[str, Any] | str | Path,
    master: InstrumentMaster,
    sectors: SectorMap,
    on: date | None = None,
    **kwargs: Any,
) -> ResolvedUniverse:
    """Convenience: resolve a spec given as a model, dict, YAML text or a file ``Path``."""
    if isinstance(spec, Mapping):
        spec = UniverseSpec.from_dict(spec)
    elif isinstance(spec, Path):
        spec = UniverseSpec.load(spec)
    elif isinstance(spec, str):
        spec = UniverseSpec.from_yaml(spec)
    return UniverseResolver(master, sectors, **kwargs).resolve(spec, on)


__all__ = [
    "Exclude",
    "Filters",
    "FuturesSelection",
    "Include",
    "OptionsSelection",
    "ResolvedInstrument",
    "ResolvedUniverse",
    "StoreBars",
    "UniverseResolver",
    "UniverseSpec",
    "UnknownUniverseError",
    "load_universe",
    "resolve_universe",
    "sync_universe",
]
