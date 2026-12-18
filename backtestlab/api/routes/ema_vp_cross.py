"""EMA Cross + Volume: the any_ema_vp_cross strategy on one stock or ETF."""

from __future__ import annotations

from fastapi import APIRouter

from backtestlab.services import ema_vp_cross as svc

router = APIRouter(prefix="/ema-vp-cross", tags=["ema-vp-cross"])


@router.get(
    "/symbols",
    response_model=list[svc.SymbolChoice],
    summary="NSE stocks and ETFs with stored daily bars",
)
def symbols() -> list[svc.SymbolChoice]:
    return svc.list_symbols()


@router.post(
    "",
    response_model=svc.EmaVpCrossResult,
    summary="Backtest EMA 9/26 cross + RSI divergence + Volume Profile on one symbol",
)
def run(req: svc.EmaVpCrossRequest) -> svc.EmaVpCrossResult:
    return svc.run_ema_vp_cross(req)
