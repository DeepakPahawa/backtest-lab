"""Benchmark comparison: buy-and-hold of the traded symbols and the relevant index.

The index is the sectoral index (NIFTY PHARMA, NIFTY IT, ...) that holds every traded
symbol, else NIFTY 50; ``--benchmark NAME`` overrides it. Index bars are read from the store
(``NSE:<Kite index symbol>``, e.g. ``NSE:NIFTY PHARMA``); fetch them like any symbol.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

import pandas as pd

from backtestlab.data.sector_map import INDICES, canonical_index_name, find_index
from backtestlab.results.metrics import period_return_pct

DEFAULT_INDEX = "NIFTY 50"
BROAD = ("NIFTY 50", "NIFTY NEXT 50", "NIFTY 100", "NIFTY 200", "NIFTY 500")
SECTORAL = tuple(
    d.name
    for d in INDICES
    if d.name not in BROAD and "MIDCAP" not in d.name and "SMALLCAP" not in d.name
)


def choose_index(symbols: Iterable[str], members: Callable[[str], Iterable[str] | None]) -> str:
    """The narrowest sectoral index containing every symbol, else NIFTY 50."""
    wanted = {s.upper() for s in symbols}
    if not wanted:
        return DEFAULT_INDEX
    fits: list[tuple[int, str]] = []
    for name in SECTORAL:
        got = members(name)
        if got is None:
            continue
        mem = {s.upper() for s in got}
        if wanted <= mem:
            fits.append((len(mem), name))
    return min(fits)[1] if fits else DEFAULT_INDEX


def index_key(name: str) -> str:
    """Store key of an index's bars, e.g. ``NSE:NIFTY 50``."""
    d = find_index(name)
    return f"NSE:{d.kite_symbol if d else canonical_index_name(name)}"


def benchmark_metrics(
    symbol_closes: Mapping[str, pd.Series],
    index_name: str | None,
    index_closes: pd.Series | None,
    start: Any,
    end: Any,
    *,
    strategy_return_pct: float | None = None,
) -> dict[str, Any]:
    """``benchmark_*`` metrics for ``run_metrics`` (overall scope)."""
    bh = [
        r
        for r in (period_return_pct(c, start, end) for c in symbol_closes.values())
        if r is not None
    ]
    out: dict[str, Any] = {
        "benchmark_bh_return_pct": sum(bh) / len(bh) if bh else None,
        "benchmark_index": index_name,
        "benchmark_index_return_pct": (
            period_return_pct(index_closes, start, end) if index_closes is not None else None
        ),
    }
    if strategy_return_pct is not None:
        for k in ("bh", "index"):
            ref = out[f"benchmark_{k}_return_pct"]
            out[f"benchmark_excess_vs_{k}_pct"] = None if ref is None else strategy_return_pct - ref
    return out
