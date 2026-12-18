"""Resolve a spec's universes (index / industry / list / symbols / generators) to symbol sets.

Uses the sector map (NSE constituent snapshots + industries), so it needs no Kite session or
instrument master: whether a symbol has *bars* is checked later, per job.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from backtestlab.data.sector_map import INDICES, SectorMap, canonical_index_name
from backtestlab.data.universe import load_universe
from backtestlab.experiments.spec import BROAD_INDICES, SpecError, UniverseRef


@dataclass
class ResolvedUniverse:
    name: str
    symbols: list[str]
    notes: list[str] = field(default_factory=list)


def _members(sectors: SectorMap, index: str, on: date, notes: list[str]) -> list[str]:
    m = sectors.members(index, on)
    if m is None:
        raise SpecError(
            f"No constituents stored for {index!r}. Load them with `backtestlab universe sync`."
        )
    notes.extend(m.notes)
    return list(m.symbols)


def _finish(
    ref: UniverseRef, name: str, symbols: Sequence[str], notes: list[str]
) -> ResolvedUniverse:
    drop = {s.upper() for s in ref.exclude}
    syms = sorted({s.upper() for s in symbols} - drop)
    if ref.max_symbols:
        syms = syms[: ref.max_symbols]
    return ResolvedUniverse(name, syms, notes)


def resolve_universes(
    refs: Sequence[UniverseRef], sectors: SectorMap, data_dir: Path, on: date
) -> list[ResolvedUniverse]:
    """Every universe the refs describe, names unique, empty ones dropped (with a note)."""
    sectors.ensure_seeded()
    out: list[ResolvedUniverse] = []
    for ref in refs:
        out.extend(_resolve_one(ref, sectors, data_dir, on))
    names = [u.name for u in out]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        raise SpecError(f"Duplicate universe name(s): {', '.join(sorted(dup))}")
    return out


def _resolve_one(  # noqa: PLR0911
    ref: UniverseRef, sectors: SectorMap, data_dir: Path, on: date
) -> list[ResolvedUniverse]:
    notes: list[str] = []
    if ref.each == "sectoral_indices":
        names = [d.name for d in INDICES if d.name not in BROAD_INDICES]
        return _each_index(ref, sectors, names, on)
    if ref.each == "indices":
        return _each_index(ref, sectors, [canonical_index_name(x) for x in ref.of], on)
    if ref.each == "industries":
        return _each_industry(ref, sectors, on)
    if ref.index and not (ref.industry or ref.sector):
        canon = canonical_index_name(ref.index)
        syms = _members(sectors, canon, on, notes)
        return [_finish(ref, ref.name or canon, syms, notes)]
    if ref.industry or ref.sector:
        found = sectors.symbols_matching(
            industries=[ref.industry] if ref.industry else [],
            sectors=[ref.sector] if ref.sector else [],
            on=on,
        )
        label = ref.industry or ref.sector or ""
        if ref.index:
            found &= set(_members(sectors, canonical_index_name(ref.index), on, notes))
            label = f"{label} in {canonical_index_name(ref.index)}"
        return [_finish(ref, ref.name or label, sorted(found), notes)]
    if ref.symbols:
        return [_finish(ref, ref.name or "symbols", ref.symbols, notes)]
    assert ref.symbol_list
    return [
        _finish(
            ref,
            ref.name or ref.symbol_list,
            load_universe(ref.symbol_list, data_dir, sectors),
            notes,
        )
    ]


def _each_index(
    ref: UniverseRef, sectors: SectorMap, names: Sequence[str], on: date
) -> list[ResolvedUniverse]:
    out: list[ResolvedUniverse] = []
    for name in names:
        notes: list[str] = []
        m = sectors.members(name, on)
        if m is None:
            continue  # an index never loaded: nothing to run
        notes.extend(m.notes)
        u = _finish(ref, name, m.symbols, notes)
        if u.symbols:
            out.append(u)
    if not out:
        raise SpecError("No index constituents are stored; run `backtestlab universe sync`")
    return out


def _each_industry(ref: UniverseRef, sectors: SectorMap, on: date) -> list[ResolvedUniverse]:
    notes: list[str] = []
    members: set[str] = set()
    for idx in ref.of:
        members |= set(_members(sectors, canonical_index_name(idx), on, notes))
    by_industry: dict[str, list[str]] = {}
    for sym, c in sectors.classify_all(on).items():
        if sym in members and c.industry:
            by_industry.setdefault(c.industry, []).append(sym)
    out = []
    for label in sorted(by_industry):
        u = _finish(ref, label, by_industry[label], list(notes))
        if u.symbols:
            out.append(u)
    return out
