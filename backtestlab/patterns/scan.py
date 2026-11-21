"""Run pattern detectors over bars: detector selection and the per-series scan."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pandas as pd

from backtestlab.core import registry
from backtestlab.core.interfaces import PatternDetector, PatternEvent
from backtestlab.patterns.stats import OutcomeResult, evaluate_outcome


def select_detectors(
    names: Sequence[str] = (),
    kind: str | None = None,
    params: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[PatternDetector[Any]]:
    """Detectors by registered name or by an event name they emit (``support_zone``), or all
    of ``kind`` (``chart`` / ``candlestick`` / ``all``) when no names are given."""
    params = params or {}
    all_names = registry.patterns.names()
    chosen: list[str] = []
    if names:
        for raw in names:
            n = raw.strip().lower()
            if n in all_names:
                chosen.append(n)
                continue
            emitters = [d for d in all_names if n in registry.patterns.get(d).patterns]
            if not emitters:
                raise registry.UnknownPluginError(
                    f"Unknown pattern {raw!r}. Available: {', '.join(all_names)}"
                )
            chosen += emitters
    else:
        chosen = [
            d for d in all_names if kind in (None, "all") or registry.patterns.get(d).kind == kind
        ]
    seen: list[str] = list(dict.fromkeys(chosen))
    return [registry.patterns.create(n, params.get(n)) for n in seen]


@dataclass(frozen=True)
class Found:
    detector: PatternDetector[Any]
    event: PatternEvent
    outcome: OutcomeResult


def scan_bars(
    bars: pd.DataFrame,
    detectors: Sequence[PatternDetector[Any]],
    *,
    since: datetime | None = None,
    horizon: int = 20,
    min_confidence: float = 0.0,
) -> list[Found]:
    """Every event from ``detectors`` confirmed at or after ``since``, with its outcome.

    Detection runs on the full history given (so pivots and ATR are warmed up before
    ``since``); only the reported events are filtered.
    """
    found: list[Found] = []
    cutoff = pd.Timestamp(since) if since is not None else None
    for det in detectors:
        for ev in det.detect(bars):
            if cutoff is not None and pd.Timestamp(ev.timestamp) < cutoff:
                continue
            if ev.confidence < min_confidence:
                continue
            found.append(Found(det, ev, evaluate_outcome(bars, ev, horizon)))
    found.sort(key=lambda x: (x.event.timestamp, x.event.pattern))
    return found


__all__ = ["Found", "scan_bars", "select_detectors"]
