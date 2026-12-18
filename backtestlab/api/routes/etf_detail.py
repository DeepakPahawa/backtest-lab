"""ETF Detail: underlying assets, NAV and trade-ready numbers for one ETF."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from backtestlab.services import etf_detail as svc

router = APIRouter(prefix="/etf-detail", tags=["etf-detail"])


@router.get(
    "",
    response_model=svc.Screener,
    summary="Every ETF with category, average and live volume, for sorting and filtering",
)
def screener() -> Any:
    return svc.get_screener()


@router.get(
    "/{symbol}",
    response_model=svc.EtfDetail,
    summary="One ETF: profile, price stats, NAV, underlying holdings and a trade ticket",
)
def detail(symbol: str, amount: float = Query(default=100_000.0, gt=0, le=1e9)) -> Any:
    return svc.get_etf_detail(symbol, amount)
