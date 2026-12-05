"""Pattern scans (job), stored detections and their historical success rates."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Query

from backtestlab.api.routes.deps import Jobs, submit
from backtestlab.api.schemas import Job
from backtestlab.services import patterns as svc

router = APIRouter(prefix="/patterns", tags=["patterns"])


@router.post(
    "/scan",
    status_code=202,
    response_model=Job,
    summary="Detect chart / candlestick patterns on a universe (background job)",
)
def scan(req: svc.PatternScanRequest, jobs: Jobs) -> Job:
    from backtestlab.services.common import get_ctx
    from backtestlab.services.universes import resolve_symbols

    symbols = resolve_symbols(get_ctx(), req.universe)
    return submit(
        jobs, "pattern_scan", req.model_dump(mode="json"), f"pattern scan x{len(symbols)}"
    )


@router.get("", summary="Stored pattern detections with outcomes")
def list_patterns(
    pattern: Annotated[list[str] | None, Query()] = None,
    timeframe: str | None = None,
    symbol: Annotated[list[str] | None, Query()] = None,
    since: date | None = None,
    limit: Annotated[int, Query(ge=1, le=20000)] = 500,
) -> list[dict[str, Any]]:
    return svc.list_stored(pattern, timeframe, symbol, since, limit)


@router.get("/stats", summary="Historical success rate of patterns (target before invalidation)")
def stats(
    by: Annotated[list[str] | None, Query(description="pattern, timeframe, industry, ...")] = None,
    pattern: Annotated[list[str] | None, Query()] = None,
    timeframe: str | None = None,
    industry: str | None = None,
    min_count: int = 1,
) -> list[dict[str, Any]]:
    return svc.stats(by or ["pattern", "timeframe"], pattern, timeframe, industry, min_count)


@router.get("/{pattern_id}", summary="One stored pattern: key points, lines and surrounding bars")
def pattern(pattern_id: int, pad: Annotated[int, Query(ge=0, le=500)] = 30) -> dict[str, Any]:
    return svc.pattern_detail(pattern_id, pad)
