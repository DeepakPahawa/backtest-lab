"""Stock Trend Plan: the ETF trend plan strategy on the NIFTY 500 stocks, by sector."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backtestlab.services import stock_trend_plan as svc

router = APIRouter(prefix="/stock-trend-plan", tags=["stock-trend-plan"])


@router.post("", summary="Simulate the trend plan on NIFTY 500 stocks, with a sector breakdown")
def run(req: svc.StockTrendPlanRequest) -> dict[str, Any]:
    return svc.run_stock_trend_plan(req)


@router.get("/options", summary="Strategies the page can apply and the years the data covers")
def options() -> dict[str, Any]:
    return svc.stock_options()


@router.get("/stocks", summary="Every NIFTY 500 stock with its sector and industry")
def stocks() -> list[dict[str, Any]]:
    return svc.list_stocks()
