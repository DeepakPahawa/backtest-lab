"""Live / paper trading: status, kill switch, arming, watchlist, manual runs and history."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from backtestlab.services import live as svc

router = APIRouter(prefix="/live", tags=["live"])


class KillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool = True
    reason: str = Field(default="", max_length=200)


class ArmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool = True
    confirm: str | None = Field(default=None, description='Must be "LIVE" to arm.')


class WatchlistRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: list[str] = Field(min_length=1, max_length=svc.MAX_WATCHLIST)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dry_run: bool = True
    confirm: str | None = Field(
        default=None, description='Must be "LIVE" for a non-dry run in live mode.'
    )


@router.get("/status", summary="Mode, switches, watchlist, Kite session, today's signals")
def status() -> dict[str, Any]:
    return svc.live_status()


@router.post("/kill", summary="Turn the kill switch on (no new buys) or off")
def kill(body: KillRequest) -> dict[str, Any]:
    return svc.set_kill_switch(body.on, body.reason)


@router.post("/arm", summary='Arm (confirm="LIVE") or disarm real-order placement')
def arm(body: ArmRequest) -> dict[str, Any]:
    return svc.set_armed(body.on, body.confirm)


@router.put("/watchlist", summary="Replace the watched symbols")
def watchlist(body: WatchlistRequest) -> dict[str, Any]:
    return svc.set_watchlist(body.symbols)


@router.post("/run", summary="Run today's check now (dry run by default)")
def run(body: RunRequest | None = None) -> dict[str, Any]:
    body = body or RunRequest()
    return svc.run_now(dry_run=body.dry_run, confirm=body.confirm)


@router.post("/reconcile", summary="Sync fills and GTTs now")
def reconcile() -> dict[str, Any]:
    return svc.reconcile()


@router.get("/signals", summary="Daily verdicts per symbol")
def signals(days: Annotated[int, Query(ge=1, le=3650)] = 30) -> list[dict[str, Any]]:
    return svc.list_signals(days)


@router.get("/orders", summary="Buy orders, newest first")
def orders(limit: Annotated[int, Query(ge=1, le=5000)] = 200) -> list[dict[str, Any]]:
    return svc.list_orders(limit)


@router.get("/positions", summary="Positions and their GTT targets, newest first")
def positions(limit: Annotated[int, Query(ge=1, le=5000)] = 200) -> list[dict[str, Any]]:
    return svc.list_positions(limit)


@router.get("/audit", summary="Audit trail, newest first")
def audit(limit: Annotated[int, Query(ge=1, le=5000)] = 100) -> list[dict[str, Any]]:
    return svc.list_audit(limit)
