"""Kite session, data fetch jobs, stored-data status, quality and bars."""

from __future__ import annotations

from datetime import date
from html import escape
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from backtestlab.api.routes.deps import Jobs, submit
from backtestlab.api.schemas import InstrumentsSyncRequest, Job, KiteSessionRequest
from backtestlab.core.enums import Exchange
from backtestlab.services import data as svc
from backtestlab.services.common import ServiceError
from backtestlab.services.etf_trend_alerts import after_login

router = APIRouter(tags=["data"])


# --------------------------------------------------------------------------- Kite


@router.get("/kite/status", summary="Is a valid Kite session cached?")
def kite_status(
    check: Annotated[bool, Query(description="Also ask Kite.")] = False,
) -> dict[str, Any]:
    return svc.kite_status(check=check)


@router.get("/kite/login-url", summary="Kite login URL to open in a browser")
def kite_login_url() -> dict[str, str]:
    return svc.kite_login_url()


@router.post("/kite/session", summary="Finish login with the request_token (or redirect URL)")
def kite_session(body: KiteSessionRequest) -> dict[str, Any]:
    return svc.kite_complete_login(body.token_or_url)


@router.get(
    "/kite/login",
    response_class=RedirectResponse,
    summary="Open Zerodha's login page (the link in login reminders)",
)
def kite_login() -> RedirectResponse:
    return RedirectResponse(svc.kite_login_url()["url"], status_code=307)


@router.get(
    "/kite/callback",
    response_class=HTMLResponse,
    summary="Redirect target of the Kite login (set it as your app's redirect URL)",
)
def kite_callback(
    request: Request,
    background: BackgroundTasks,
    request_token: str | None = None,
    status: str | None = None,
) -> HTMLResponse:
    if not request_token or status not in (None, "success"):
        raise ServiceError("Kite did not return a request_token; log in again.", 400)
    # the whole query, so the login's ``state`` is checked against the one handed out
    st = svc.kite_complete_login(f"?{request.url.query}", require_state=True)
    who = escape(str(st.get("user_id") or ""))
    background.add_task(after_login)  # Telegram confirmation + an immediate ETF scan (if enabled)
    return HTMLResponse(
        f"<h3>Logged in to Kite {who}</h3>"
        "<p>You can close this tab and return to the dashboard.</p>"
    )


@router.post("/kite/logout", summary="Forget the cached Kite session")
def kite_logout() -> dict[str, Any]:
    return svc.kite_logout()


# --------------------------------------------------------------------------- data


@router.post(
    "/data/fetch",
    status_code=202,
    response_model=Job,
    summary="Fetch or update historical candles (background job)",
)
def data_fetch(req: svc.FetchRequest, jobs: Jobs) -> Job:
    svc.require_kite()
    if not req.resume and not req.update and req.universe is None:
        raise ServiceError("Give a universe to fetch, or set update=true", 422)
    return submit(
        jobs, "fetch", req.model_dump(mode="json"), "Update data" if req.update else "Fetch data"
    )


@router.post(
    "/data/instruments/sync",
    status_code=202,
    response_model=Job,
    summary="Download today's instrument master from Kite (background job)",
)
def instruments_sync(jobs: Jobs, body: InstrumentsSyncRequest | None = None) -> Job:
    svc.require_kite()
    payload = body.model_dump() if body else {}
    return submit(jobs, "instruments_sync", payload, "Sync instruments")


@router.get("/data/status", summary="Kite session, instrument master, stored series, fetch jobs")
def data_status() -> dict[str, Any]:
    return svc.data_status()


@router.get("/data/quality", summary="Data-quality report for stored series")
def data_quality(
    symbol: Annotated[list[str] | None, Query()] = None,
    timeframe: str | None = None,
    exchange: Exchange = Exchange.NSE,
) -> dict[str, Any]:
    return svc.quality_report(symbol, timeframe, exchange)


@router.get("/data/bars", summary="Stored OHLCV bars of one symbol in any timeframe")
def data_bars(
    symbol: str,
    timeframe: str = "1D",
    exchange: Exchange = Exchange.NSE,
    start: date | None = None,
    end: date | None = None,
    limit: Annotated[int, Query(ge=1, le=20000)] = 2000,
) -> list[dict[str, Any]]:
    bars = svc.load_bars(symbol, timeframe, exchange, start, end, limit)
    return svc.bars_records(bars)
