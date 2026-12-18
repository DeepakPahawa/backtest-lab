"""Universe selection for the API: a stock list, index, industry, sector or F&O segment."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.sector_map import SectorMap
from backtestlab.data.timeutil import now_ist
from backtestlab.data.universe import (
    StoreBars,
    UniverseResolver,
    UniverseSpec,
    UnknownUniverseError,
    load_universe,
)
from backtestlab.services.common import ServiceError


class UniverseSelector(BaseModel):
    """What to trade. Combine any of the lists; the union of matches is used.

    ``segment`` EQUITY / INDEX gives stocks / indices to trade as-is; FUTURES / OPTIONS gives
    the underlyings of F&O contracts (the strategy's signals still run on the underlying).
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="A named list such as NIFTY50.")
    segment: Segment = Segment.EQUITY
    exchange: Exchange = Exchange.NSE
    indices: list[str] = Field(default_factory=list, description='e.g. "NIFTY 500".')
    industries: list[str] = Field(default_factory=list, description="NSE industries, e.g. IT.")
    sectors: list[str] = Field(default_factory=list)
    macro_sectors: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    max_symbols: int | None = Field(default=None, ge=1)
    on: date | None = Field(default=None, description="Resolve membership as of this date.")

    @property
    def derivative(self) -> bool:
        return self.segment in (Segment.FUTURES, Segment.OPTIONS)

    def spec(self) -> UniverseSpec | None:
        """The resolver spec, or ``None`` when only a named list / explicit symbols are given."""
        has_classes = bool(self.indices or self.industries or self.sectors or self.macro_sectors)
        explicit = bool(self.symbols) and (self.derivative or self.segment is Segment.INDEX)
        if not (has_classes or explicit or self.derivative):
            return None
        data: dict[str, Any] = {
            "segment": self.segment.value,
            "exchange": self.exchange.value,
            "include": {
                "indices": self.indices,
                "industries": self.industries,
                "sectors": self.sectors,
                "macro_sectors": self.macro_sectors,
                "symbols": [s.upper() for s in self.symbols],
            },
            "exclude": {"symbols": [s.upper() for s in self.exclude]},
        }
        return UniverseSpec.from_dict(data)

    def is_empty(self) -> bool:
        return not (
            self.name
            or self.indices
            or self.industries
            or self.sectors
            or self.macro_sectors
            or self.symbols
            or self.derivative
        )


def sector_map(ctx: Any) -> SectorMap:
    sm = SectorMap(ctx.db)
    sm.ensure_seeded()
    return sm


def resolve_items(ctx: Any, sel: UniverseSelector) -> tuple[list[dict[str, Any]], list[str]]:
    """(rows, notes): one row per resolved instrument with its classification."""
    if sel.is_empty():
        raise ServiceError("Select a universe: a name, index, industry, sector or symbols", 422)
    on = sel.on or now_ist().date()
    classes = sector_map(ctx).classify_all(on)
    rows: dict[str, dict[str, Any]] = {}
    notes: list[str] = []

    def add(symbol: str, instrument: Any = None, underlying: str | None = None) -> None:
        sym = (underlying or symbol).upper()
        cls = classes.get(sym)
        rows.setdefault(
            sym,
            {
                "symbol": sym,
                "instrument": instrument.key if instrument is not None else f"{sel.exchange}:{sym}",
                "segment": instrument.segment.value if instrument is not None else "EQUITY",
                "industry": getattr(cls, "industry", None),
                "sector": getattr(cls, "sector", None),
            },
        )

    if sel.name:
        try:
            names = load_universe(sel.name, ctx.settings.data_dir, sector_map(ctx))
        except (UnknownUniverseError, FileNotFoundError) as exc:
            raise ServiceError(str(exc), 404) from exc
        for sym in names:
            add(sym)
    for sym in sel.symbols:
        if not sel.derivative and sel.segment is Segment.EQUITY:
            add(sym)
    spec = sel.spec()
    if spec is not None:
        exchanges = [spec.exchange]
        if sel.derivative:
            from backtestlab.data.derivatives import derivative_exchange

            exchanges = [derivative_exchange(spec.exchange)]
        for ex in exchanges:
            if spec.segment is not Segment.INDEX and ctx.master.latest_as_of(ex) is None:
                raise ServiceError(
                    f"No {ex.value} instruments stored. Run an instrument sync first "
                    "(Data page, or `backtestlab data instruments sync`).",
                    409,
                )
        resolver = UniverseResolver(
            ctx.master,
            sector_map(ctx),
            bars=StoreBars(ctx.store),
            data_dir=ctx.settings.data_dir,
            calendar=ctx.calendar,
        )
        res = resolver.resolve(spec, on)
        notes += res.notes + [f"{u}: {why}" for u, why in res.skipped.items()]
        for item in res.items:
            add(item.instrument.tradingsymbol, item.instrument, item.underlying)
    ordered = [rows[k] for k in sorted(rows)]
    excluded = {s.upper() for s in sel.exclude}
    ordered = [r for r in ordered if r["symbol"] not in excluded]
    if sel.max_symbols:
        ordered = ordered[: sel.max_symbols]
    return ordered, notes


def resolve_symbols(ctx: Any, sel: UniverseSelector) -> list[str]:
    rows, _ = resolve_items(ctx, sel)
    return [r["symbol"] for r in rows]


def with_availability(
    ctx: Any, rows: list[dict[str, Any]], timeframes: list[str], exchange: Exchange
) -> list[dict[str, Any]]:
    """Add ``data`` = {timeframe: stored bar count or 0} to each row."""
    tfs = [Timeframe.parse(t) for t in timeframes]
    series = {(s.key, s.timeframe): s.rows for s in ctx.store.list_series()}
    out = []
    for r in rows:
        key = f"{exchange.value}:{r['symbol']}"
        out.append({**r, "data": {tf.value: series.get((key, tf.base), 0) for tf in tfs}})
    return out
