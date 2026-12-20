"""Strategy pages: run one strategy on ETFs or stocks and keep the last run per page."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backtestlab.services import etf_trend_plan as etf
from backtestlab.services import stock_trend_plan as stock
from backtestlab.services import strategy_pages as svc
from backtestlab.services import strategy_presets as presets

router = APIRouter(prefix="/strategy-pages", tags=["strategy-pages"])


@router.get("/{page}/last-universe", summary="Which universe this page was last run on")
def last_universe(page: str) -> dict[str, Any]:
    return {"universe": svc.last_universe(page)}


@router.get(
    "/{page}/{universe}",
    response_model=svc.SavedRun | None,
    summary="The last saved run of a strategy page (null if never run)",
)
def last(page: str, universe: svc.Universe) -> svc.SavedRun | None:
    return svc.load(page, universe)


@router.post(
    "/{page}/etf",
    response_model=svc.SavedRun,
    summary="Run the page's strategy on ETFs and save the result",
)
def run_etf(page: str, req: etf.TrendPlanRequest) -> svc.SavedRun:
    return svc.run_etf(page, req)


@router.post(
    "/{page}/stock",
    response_model=svc.SavedRun,
    summary="Run the page's strategy on NIFTY 500 stocks and save the result",
)
def run_stock(page: str, req: stock.StockTrendPlanRequest) -> svc.SavedRun:
    return svc.run_stock(page, req)


@router.get(
    "/{page}/{universe}/presets",
    response_model=list[presets.Preset],
    summary="Saved presets (named, versioned settings) of a strategy page",
)
def list_presets(page: str, universe: svc.Universe) -> list[presets.Preset]:
    return presets.list_presets(page, universe)


@router.post(
    "/{page}/{universe}/presets",
    response_model=presets.Preset,
    summary="Save the page's settings as a preset; an existing name gets a new version",
)
def save_preset(page: str, universe: svc.Universe, body: presets.PresetCreate) -> presets.Preset:
    return presets.save_preset(page, universe, body)


@router.delete(
    "/{page}/{universe}/presets/{preset_id}",
    status_code=204,
    summary="Delete one saved preset version",
)
def delete_preset(page: str, universe: svc.Universe, preset_id: str) -> None:
    presets.delete_preset(page, universe, preset_id)
