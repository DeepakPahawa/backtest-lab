"""Pool simulation of a rule strategy at several profit targets."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backtestlab.services import pool_sim as svc

router = APIRouter(prefix="/pool-sim", tags=["pool-sim"])


@router.post(
    "",
    summary="Shared-pool simulation: buy each signal, sell at +N% (all free cash split)",
)
def run(req: svc.PoolSimRequest) -> dict[str, Any]:
    return svc.run_pool_sim(req)
