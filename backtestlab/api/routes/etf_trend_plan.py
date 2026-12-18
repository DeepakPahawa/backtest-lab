"""ETF Trend Plan: EMA 9/26 + RSI + Nifty SMA signal on one fund across all ETFs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backtestlab.services import etf_trend_alerts as alerts
from backtestlab.services import etf_trend_plan as svc

router = APIRouter(prefix="/etf-trend-plan", tags=["etf-trend-plan"])


@router.post("", summary="Simulate the ETF trend plan with position size, target and exclusions")
def run(req: svc.TrendPlanRequest) -> dict[str, Any]:
    return svc.run_trend_plan(req)


@router.get("/options", summary="Strategies the page can apply and the years the data covers")
def options() -> dict[str, Any]:
    return svc.etf_options()


@router.get("/etfs", summary="Every ETF with its class and gold / silver tag")
def etfs() -> list[dict[str, Any]]:
    return svc.list_etfs()


@router.get(
    "/alerts",
    response_model=alerts.AlertSelection,
    summary="The ETFs the daily Telegram alerts watch",
)
def alert_selection() -> alerts.AlertSelection:
    return alerts.alert_selection()


@router.put(
    "/alerts",
    response_model=alerts.AlertSelection,
    summary="Choose the ETFs the daily Telegram alerts watch (read-only: places no orders)",
)
def save_alert_selection(req: alerts.AlertSelectionRequest) -> alerts.AlertSelection:
    return alerts.save_alert_selection(req)


@router.post(
    "/alerts/scan",
    response_model=alerts.ScanSummary,
    summary="Scan the watched ETFs now with live quotes (needs today's Kite login; sends nothing)",
)
def scan_alerts_now() -> alerts.ScanSummary:
    return alerts.scan_now()
