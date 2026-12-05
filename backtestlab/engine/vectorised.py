"""Vectorised fast path for simple long-only strategies.

A strategy opts in by implementing ``vector_signals(bars) -> VectorSignals | None`` on its
prepared bars: boolean ``entries`` / ``exits`` that do not depend on the position (crossovers,
thresholds). The fast path then:

* skips the per-bar strategy calls and context updates;
* walks only the bars where a signal fires (the same state machine as the event loop: an
  entry while flat fills at the next open, an exit while long fills at the next open);
* books every fill through the event loop's :class:`~backtestlab.engine.backtester.Broker`,
  so sizing, slippage and charges are the same code;
* builds the equity curve with array operations per trade.

It refuses (:class:`FastPathUnsupportedError`, and the engine falls back to the event loop) when
the strategy has exit rules, patterns, non-``same`` execution, or a fill model other than
``next_open``. Tests check it produces the same trades as the event loop.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast

import numpy as np
import pandas as pd

from backtestlab.core.enums import ExitReason, SignalAction
from backtestlab.core.interfaces import Strategy, VectorSignals
from backtestlab.core.models import Instrument, Signal
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.execution import ExecutionSpec


class FastPathUnsupportedError(RuntimeError):
    """The strategy or config needs the event loop."""


def run_vectorised(  # noqa: PLR0912, PLR0915
    strategy: Strategy[Any],
    instrument: Instrument,
    frames: Mapping[Timeframe, pd.DataFrame],
    cfg: Any,
    *,
    timeframe: Timeframe | None = None,
    execution: ExecutionSpec | None = None,
    start: datetime | None = None,
    cache: Any = None,
) -> Any:
    from backtestlab.engine.backtester import (
        Broker,
        Plugins,
        SymbolBook,
        _new_result,
        _Pending,
    )

    fn = getattr(strategy, "vector_signals", None)
    spec = execution or ExecutionSpec.parse(strategy.default_execution)
    why = None
    if fn is None:
        why = "strategy has no vector_signals"
    elif tuple(strategy.exits()):
        why = "strategy has exit rules"
    elif tuple(strategy.required_patterns()):
        why = "strategy uses patterns"
    elif spec.type != "same":
        why = "derivative execution"
    elif cfg.fill_model != "next_open":
        why = f"fill model {cfg.fill_model}"
    if why:
        raise FastPathUnsupportedError(why)
    book = SymbolBook(
        strategy,
        instrument,
        frames,
        timeframe=timeframe,
        execution=spec,
        start=start,
        cache=cache,
    )
    vs = cast(Any, fn)(book.prepared)
    if vs is None:
        raise FastPathUnsupportedError("vector_signals declined these params")
    result = _new_result(strategy, book.plan.primary, "single", cfg, spec)
    result.symbols = [book.key]
    result.fast_path = True
    broker = Broker(cfg, Plugins.build(cfg), result)
    broker.books = [book]
    n = book.n
    if n == 0:
        result.notes.append("no bars")
        return result
    entries = np.asarray(vs.entries.reindex(book.prepared.index).fillna(False), dtype=bool)
    exits = np.asarray(vs.exits.reindex(book.prepared.index).fillna(False), dtype=bool)
    lo_i, hi_i = book.first, n - 2  # bars on which on_bar runs
    window = np.zeros(n, dtype=bool)
    if hi_i >= lo_i:
        window[lo_i : hi_i + 1] = True
    events = np.flatnonzero((entries | exits) & window)

    s = book.series
    equity = np.full(n, np.nan)
    cash_track = np.full(n, np.nan)
    long_from = -1
    segments: list[tuple[int, int, float, int]] = []  # (from, to_excl, entry_px, qty)

    def ts(i: int) -> pd.Timestamp:
        return s.stamps[i]

    def close_at(i: int, reason: ExitReason, note: str) -> None:
        nonlocal long_from
        pos = book.pos
        assert pos is not None
        # fold bars [long_from, i) into excursions / bars held, like the event loop
        e = long_from
        hi, lo = float(s.h[e:i].max()), float(s.lo[e:i].min())
        pos.exec_pos = pos.exec_pos.model_copy(
            update={
                "bars_held": i - e,
                "max_favorable_price": hi,
                "max_adverse_price": lo,
            }
        )
        segments.append((e, i, pos.exec_pos.entry_price, pos.quantity))
        broker.close(
            book,
            i - 1 if reason is ExitReason.END_OF_DATA else i,
            float(s.c[n - 1]) if reason is ExitReason.END_OF_DATA else float(s.o[i]),
            reason,
            note,
        )
        long_from = -1

    cash_points: list[tuple[int, float]] = [(0, broker.cash)]
    for t in events.tolist():
        if book.pos is None and entries[t]:
            sig = Signal(
                timestamp=ts(t).to_pydatetime(),
                instrument=book.key,
                action=SignalAction.ENTER_LONG,
                reason=vs.entry_reason,
            )
            result.signals.append(sig)
            broker._equity = broker.cash
            got = broker.try_enter(book, t + 1, _Pending(sig, 1, t), at_close=False)
            if got:
                long_from = t + 1
                cash_points.append((t + 1, broker.cash))
        elif book.pos is not None and long_from <= t and exits[t]:
            result.signals.append(
                Signal(
                    timestamp=ts(t).to_pydatetime(),
                    instrument=book.key,
                    action=SignalAction.EXIT,
                    reason=vs.exit_reason,
                )
            )
            close_at(t + 1, ExitReason.SIGNAL, vs.exit_reason)
            cash_points.append((t + 1, broker.cash))
    if book.pos is not None:
        close_at(n, ExitReason.END_OF_DATA, "")
        cash_points.append((n - 1, broker.cash))

    # equity: cash as a step function plus each position's mark-to-market
    for k, (i, c) in enumerate(cash_points):
        end = cash_points[k + 1][0] if k + 1 < len(cash_points) else n
        cash_track[i:end] = c
    equity[:] = cash_track
    for e, x, px, qty in segments:
        equity[e:x] += (s.c[e:x] - px) * qty
    equity[n - 1] = broker.cash
    result.equity = pd.Series(
        equity[book.first :], index=s.stamps[book.first :], name="equity"
    ).dropna()
    result.bars = max(0, n - book.first)
    return result


__all__ = ["FastPathUnsupportedError", "VectorSignals", "run_vectorised"]
