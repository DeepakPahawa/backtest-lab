"""Create backtest runs (jobs) and read their results."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response

from backtestlab.api.routes.deps import Jobs, submit
from backtestlab.api.schemas import Job
from backtestlab.services import backtests as bt
from backtestlab.services import results as res

router = APIRouter(prefix="/backtests", tags=["backtests"])


@router.post(
    "",
    status_code=202,
    response_model=Job,
    summary="Run a backtest on a universe (background job)",
)
def create_backtest(req: bt.BacktestRequest, jobs: Jobs) -> Job:
    """Runs one backtest per requested timeframe and saves each. The request is validated
    first (strategy, params, engine settings, universe), so mistakes are a `4xx` here rather
    than a failed job. The finished job's `result.runs[].run_id` are the run ids to read."""
    symbols = bt.validate(req)
    title = f"{req.strategy} on {len(symbols)} symbols ({', '.join(req.timeframes)})"
    return submit(jobs, "backtest", req.model_dump(mode="json"), title)


@router.get("", summary="Stored runs, newest first")
def list_backtests(
    strategy: str | None = None,
    status: str | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[dict[str, Any]]:
    return res.list_runs(strategy, status, limit)


@router.get("/{run_id}", summary="One run with its overall metrics (id prefix accepted)")
def get_backtest(run_id: str) -> dict[str, Any]:
    return res.get_run(run_id)


@router.delete("/{run_id}", status_code=204, summary="Delete a run and its trades")
def delete_backtest(run_id: str) -> Response:
    res.delete_run(run_id)
    return Response(status_code=204)


@router.get("/{run_id}/trades", summary="Trades with SUCCESS / FAILURE / BREAKEVEN outcome")
def trades(run_id: str, symbol: str | None = None, outcome: str | None = None) -> list[Any]:
    return res.run_trades(run_id, symbol, outcome)


@router.get("/{run_id}/metrics", summary="Metrics: overall, or per symbol/industry/year/...")
def metrics(run_id: str, scope: str | None = None) -> list[dict[str, Any]]:
    return res.run_metrics(run_id, scope)


@router.get("/{run_id}/equity", summary="Equity curve with drawdown %")
def equity(run_id: str) -> dict[str, Any]:
    return res.run_equity(run_id)


@router.get(
    "/{run_id}/chart",
    summary="Candles + strategy indicators + trade markers + detected patterns for one symbol",
)
def chart(
    run_id: str,
    symbol: str,
    patterns: bool = True,
    candlestick_patterns: bool = False,
    max_bars: Annotated[int, Query(ge=50, le=10000)] = 1500,
) -> dict[str, Any]:
    return res.run_chart(
        run_id,
        symbol,
        patterns=patterns,
        candlestick_patterns=candlestick_patterns,
        max_bars=max_bars,
    )
