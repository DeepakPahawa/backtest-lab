"""BTST strategy results: a saved btst_momentum run replayed through one compounding pool."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backtestlab.services import btst as svc

router = APIRouter(prefix="/btst", tags=["btst"])


@router.get("/runs", summary="Completed btst_momentum runs, newest first")
def runs() -> list[dict[str, Any]]:
    return svc.btst_runs()


@router.post("", summary="Replay a BTST run with a starting capital and stock filters")
def run(req: svc.BtstRequest) -> dict[str, Any]:
    return svc.run_btst(req)


@router.post("/exit-grid", summary="Final amount for every target x stop pair")
def exit_grid(req: svc.BtstRequest) -> dict[str, Any]:
    return svc.exit_grid(req)
