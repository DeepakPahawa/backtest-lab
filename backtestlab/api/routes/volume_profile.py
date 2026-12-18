"""Volume Profile: POC and value area per day / week / month for one NSE symbol."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from backtestlab.services import volume_profile as svc

router = APIRouter(prefix="/volume-profile", tags=["volume-profile"])


@router.get(
    "/symbols",
    response_model=list[svc.SymbolInfo],
    summary="NSE symbols with stored daily bars, and whether 5min / 1H bars exist",
)
def symbols() -> list[svc.SymbolInfo]:
    return svc.list_symbols()


@router.get(
    "",
    response_model=svc.VolumeProfileResult,
    summary="Volume profile (POC, VAH, VAL, rows) of the last N days / weeks / months",
)
def profile(req: Annotated[svc.VolumeProfileRequest, Query()]) -> svc.VolumeProfileResult:
    return svc.run_volume_profile(req)
