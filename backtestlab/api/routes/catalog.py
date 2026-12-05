"""Plugins, instruments, universes and industries."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from backtestlab import settings as _settings
from backtestlab.api.routes.deps import Jobs
from backtestlab.core.enums import Exchange, Segment
from backtestlab.data.universe import BUNDLED_DIR
from backtestlab.services import plugins as plugin_service
from backtestlab.services.common import ServiceError, clean, get_ctx
from backtestlab.services.universes import (
    UniverseSelector,
    resolve_items,
    sector_map,
    with_availability,
)

router = APIRouter(tags=["catalog"])


@router.get("/health", summary="Liveness and basic config")
def health(jobs: Jobs) -> dict[str, Any]:
    from backtestlab.api.app import __version__

    s = _settings.get_settings()
    return {
        "status": "ok",
        "version": __version__,
        "data_dir": str(s.data_dir),
        "job_mode": jobs.mode,
    }


@router.get(
    "/plugins",
    summary="Strategies, indicators, patterns and engine plugins, with parameter schemas",
)
def plugins(
    kind: Annotated[
        str | None,
        Query(
            description="strategies | indicators | patterns | cost_models | slippage_models | "
            "fill_models | sizers | outcome_classifiers. Omit for the main three plus engine."
        ),
    ] = None,
) -> dict[str, list[dict[str, Any]]]:
    return plugin_service.list_plugins(kind)


@router.get("/plugins/{kind}/{name}", summary="One plugin with its JSON-schema params")
def plugin(kind: str, name: str) -> dict[str, Any]:
    return plugin_service.get_plugin(kind, name)


@router.get("/instruments", summary="Search the instrument master")
def instruments(
    q: Annotated[str | None, Query(description="Substring of the symbol or name.")] = None,
    exchange: Exchange = Exchange.NSE,
    segment: Segment | None = Segment.EQUITY,
    limit: Annotated[int, Query(ge=1, le=1000)] = 50,
) -> dict[str, Any]:
    ctx = get_ctx()
    rows = ctx.master.list(exchange, segment=segment)
    if q:
        needle = q.upper()
        rows = [
            r for r in rows if needle in r.tradingsymbol.upper() or needle in (r.name or "").upper()
        ]
    return clean(
        {
            "total": len(rows),
            "synced": ctx.master.latest_as_of(exchange),
            "items": [r.model_dump(mode="json") for r in rows[:limit]],
        }
    )


@router.get("/indices", summary="Indices with stored constituents")
def indices() -> list[dict[str, Any]]:
    return clean(sector_map(get_ctx()).snapshots())


@router.get("/industries", summary="Industries / sectors with stock counts")
def industries(
    level: Annotated[str, Query(pattern="^(industry|sector|macro_sector)$")] = "industry",
    index: Annotated[str | None, Query(description="Count only this index's members.")] = None,
) -> list[dict[str, Any]]:
    from backtestlab.data.timeutil import now_ist

    sm = sector_map(get_ctx())
    day = now_ist().date()
    if index:
        members = sm.members(index, day)
        if members is None:
            raise ServiceError(f"No constituents stored for {index!r}", 404)
        classes = sm.classify_all(day)
        counts: dict[str, int] = {}
        for sym in members.symbols:
            label = getattr(classes.get(sym), level, None) or "(unclassified)"
            counts[label] = counts.get(label, 0) + 1
    else:
        counts = sm.labels(level, day)
    return [{"name": k, "stocks": n} for k, n in sorted(counts.items())]


@router.get("/universes", summary="Named symbol lists (NIFTY50, ...)")
def universes() -> list[dict[str, Any]]:
    ctx = get_ctx()
    names: dict[str, str] = {}
    for folder, origin in ((BUNDLED_DIR, "bundled"), (ctx.settings.data_dir / "universes", "user")):
        if folder.is_dir():
            for p in sorted(folder.glob("*.txt")):
                names[p.stem.upper()] = origin
    return [{"name": n, "origin": o} for n, o in sorted(names.items())]


@router.post(
    "/universes/resolve",
    summary="Resolve a universe selection to concrete symbols (with stored-data coverage)",
)
def resolve(
    selector: UniverseSelector,
    timeframes: Annotated[
        list[str] | None, Query(description="Report stored bars for these.")
    ] = None,
) -> dict[str, Any]:
    ctx = get_ctx()
    rows, notes = resolve_items(ctx, selector)
    if timeframes:
        rows = with_availability(ctx, rows, timeframes, selector.exchange)
    return {"count": len(rows), "items": rows, "notes": notes}
