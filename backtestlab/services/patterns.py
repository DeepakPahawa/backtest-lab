"""Pattern scans over stored bars, and the historical success rate of detected patterns."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.patterns.scan import scan_bars, select_detectors
from backtestlab.patterns.stats import PatternRecord, PatternStore
from backtestlab.services.backtests import parse_timeframes
from backtestlab.services.common import (
    NotFoundError,
    ServiceError,
    clean,
    day_start,
    get_ctx,
    records,
)
from backtestlab.services.universes import UniverseSelector, resolve_symbols, sector_map

Progress = Callable[[int, int, str], None]


class PatternScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    universe: UniverseSelector
    timeframe: str = "1D"
    since: date | None = Field(default=None, description="Only patterns confirmed on/after.")
    until: date | None = None
    patterns: list[str] = Field(default_factory=list, description="Detector or event names.")
    kind: str = Field(default="chart", pattern="^(chart|candlestick|all)$")
    params: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Per-detector param overrides."
    )
    horizon: int = Field(default=20, ge=1, le=500, description="Bars to judge each outcome over.")
    min_confidence: float = Field(default=0.0, ge=0, le=1)
    save: bool = True


def _classes(ctx: Any) -> dict[str, Any]:
    try:
        return dict(sector_map(ctx).classify_all())
    except Exception:  # classification is a nice-to-have for statistics
        return {}


def run_scan(req: PatternScanRequest, progress: Progress | None = None) -> dict[str, Any]:
    ctx = get_ctx()
    tf = parse_timeframes([req.timeframe])[0]
    symbols = resolve_symbols(ctx, req.universe)
    if not symbols:
        raise ServiceError("The selected universe has no symbols", 422)
    try:
        names = [d.name for d in select_detectors(req.patterns, req.kind)]
        dets = select_detectors(names, None, req.params)
    except registry.UnknownPluginError as exc:
        raise ServiceError(str(exc), 404) from exc
    classes = _classes(ctx)
    start, end = day_start(req.since), day_start(req.until)
    exch = req.universe.exchange
    found: list[tuple[str, str, Any]] = []
    missing: list[str] = []
    for n, sym in enumerate(symbols, start=1):
        if progress:
            progress(n - 1, len(symbols), f"scanning {sym}")
        key = f"{exch.value}:{sym}"
        info = ctx.store.series_info(key, tf.base)
        if info is None:
            missing.append(sym)
            continue
        bars = ctx.loader.load(info.instrument, tf)
        for f in scan_bars(
            bars, dets, since=start, horizon=req.horizon, min_confidence=req.min_confidence
        ):
            if end is not None and f.event.timestamp.date() > end.date():
                continue
            found.append((key, sym, f))
    ids: list[int | None] = [None] * len(found)
    if req.save and found:
        recs = [
            PatternRecord(
                instrument_key=key,
                symbol=sym,
                timeframe=tf.value,
                detector=f.detector.name,
                kind=f.detector.kind,
                event=f.event,
                outcome=f.outcome,
                params=f.detector.params.model_dump(mode="json"),
                industry=getattr(classes.get(sym), "industry", None),
                sector=getattr(classes.get(sym), "sector", None),
            )
            for key, sym, f in found
        ]
        ids = list(PatternStore(ctx.db).save(recs))
    rows = sorted(
        (
            {
                "id": rid,
                "symbol": sym,
                "timeframe": tf.value,
                "pattern": f.event.pattern,
                "detector": f.detector.name,
                "kind": f.detector.kind,
                "bias": f.event.bias,
                "confirmed_at": f.event.timestamp,
                "level": f.event.level,
                "target": f.event.target,
                "invalidation": f.event.invalidation,
                "confidence": f.event.confidence,
                "outcome": f.outcome.outcome.value,
                "bars_to_outcome": f.outcome.bars,
            }
            for rid, (_k, sym, f) in zip(ids, found, strict=True)
        ),
        key=lambda r: (str(r["confirmed_at"]), r["symbol"]),
    )
    if progress:
        progress(len(symbols), len(symbols), "done")
    return clean(
        {
            "count": len(rows),
            "symbols_scanned": len(symbols) - len(missing),
            "missing_data": missing,
            "patterns": rows,
        }
    )


def list_stored(
    pattern: list[str] | None = None,
    timeframe: str | None = None,
    symbol: list[str] | None = None,
    since: date | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    tf = Timeframe.parse(timeframe).value if timeframe else None
    recs = PatternStore(get_ctx().db).query(
        patterns=pattern or (), timeframe=tf, symbols=symbol or (), since=day_start(since)
    )
    recs = recs[-limit:] if limit else recs
    return clean(
        [
            {
                "id": r.id,
                "symbol": r.symbol,
                "timeframe": r.timeframe,
                "pattern": r.event.pattern,
                "detector": r.detector,
                "kind": r.kind,
                "bias": r.event.bias,
                "confirmed_at": r.event.timestamp,
                "level": r.event.level,
                "target": r.event.target,
                "invalidation": r.event.invalidation,
                "confidence": r.event.confidence,
                "outcome": r.outcome.outcome.value,
                "industry": r.industry,
            }
            for r in recs
        ]
    )


def stats(
    by: list[str],
    pattern: list[str] | None = None,
    timeframe: str | None = None,
    industry: str | None = None,
    min_count: int = 1,
) -> list[dict[str, Any]]:
    tf = Timeframe.parse(timeframe).value if timeframe else None
    try:
        df = PatternStore(get_ctx().db).stats(
            tuple(by), patterns=pattern or (), timeframe=tf, industry=industry
        )
    except ValueError as exc:
        raise ServiceError(str(exc), 422) from exc
    return records(df[df["n"] >= min_count])


def pattern_detail(pattern_id: int, pad: int = 30) -> dict[str, Any]:
    """One stored pattern with its key points / lines and the bars around it."""
    ctx = get_ctx()
    rec = PatternStore(ctx.db).get(pattern_id)
    if rec is None:
        raise NotFoundError(f"No pattern with id {pattern_id}")
    tf = Timeframe.parse(rec.timeframe)
    info = ctx.store.series_info(rec.instrument_key, tf.base)
    if info is None:
        raise NotFoundError(f"No stored {tf.base.value} data for {rec.instrument_key}")
    bars = ctx.loader.load(info.instrument, tf)
    e = rec.event
    first = e.start or e.timestamp
    i0 = int(bars.index.searchsorted(pd.Timestamp(first)))
    i1 = int(bars.index.searchsorted(pd.Timestamp(e.timestamp)))
    window = bars.iloc[max(0, i0 - pad) : i1 + pad + 1]
    rows = window[["open", "high", "low", "close", "volume"]].reset_index(names="time")
    rows["time"] = rows["time"].map(lambda t: pd.Timestamp(t).isoformat())
    return clean(
        {
            "id": rec.id,
            "symbol": rec.symbol,
            "timeframe": rec.timeframe,
            "industry": rec.industry,
            "outcome": rec.outcome.outcome.value,
            "outcome_bars": rec.outcome.bars,
            "event": e.model_dump(mode="json"),
            "bars": records(rows),
        }
    )
