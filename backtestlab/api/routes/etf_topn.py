"""ETF Top-N: a rule strategy traded only on the day's N most-traded ETFs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backtestlab.services import etf_topn as svc

router = APIRouter(prefix="/etf-topn", tags=["etf-topn"])


@router.post("", summary="Simulate Top 10 / 20 / ... ETFs by daily traded value from one fund each")
def run(req: svc.EtfTopNRequest) -> dict[str, Any]:
    return svc.run_etf_topn(req)
