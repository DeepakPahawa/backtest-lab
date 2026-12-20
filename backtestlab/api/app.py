"""The FastAPI application: ``uvicorn backtestlab.api.app:app`` (or ``backtestlab api serve``)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backtestlab.api.auth import check_config, require_token
from backtestlab.api.jobs import JobManager
from backtestlab.api.routes import (
    backtests,
    btst,
    catalog,
    data,
    ema_vp_cross,
    etf_detail,
    etf_topn,
    etf_trend_plan,
    experiments,
    jobs,
    live,
    patterns,
    pool_sim,
    stock_trend_plan,
    strategy_pages,
    volume_profile,
)
from backtestlab.services.common import ServiceError
from backtestlab.settings import get_settings

try:
    __version__ = version("backtestlab")
except PackageNotFoundError:  # running from a source tree without installing
    __version__ = "0.0.0"

DESCRIPTION = """
Backtest Lab: plugins, instruments and universes, market data (Kite), backtests with success
rates, experiments, leaderboards and pattern scans.

Long work (fetching data, backtests, scans, experiments) is a **job**: the POST returns `202`
with a job id; poll `GET /jobs/{id}` until `status` is `DONE` or `FAILED`, then read `result`.

When `API_TOKEN` is set, send `Authorization: Bearer <API_TOKEN>` with every request.
"""


def create_app() -> FastAPI:
    settings = get_settings()
    check_config(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.jobs = JobManager(
            settings.data_dir / "jobs", settings.api_workers, settings.api_job_mode
        )
        yield
        app.state.jobs.shutdown()

    app = FastAPI(
        title="Backtest Lab API",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        dependencies=[Depends(require_token)],
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.api_cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(ValidationError)
    async def validation_error(_: Request, exc: ValidationError) -> JSONResponse:
        msgs = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        return JSONResponse({"detail": msgs}, status_code=422)

    for module in (
        catalog,
        data,
        backtests,
        experiments,
        patterns,
        pool_sim,
        btst,
        etf_detail,
        etf_topn,
        etf_trend_plan,
        stock_trend_plan,
        volume_profile,
        ema_vp_cross,
        strategy_pages,
        jobs,
        live,
    ):
        app.include_router(module.router)
    return app


app = create_app()
