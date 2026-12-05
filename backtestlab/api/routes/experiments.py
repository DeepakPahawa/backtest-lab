"""Experiments (batch backtests with optimisation and robustness) and the leaderboards."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response

from backtestlab.api.routes.deps import Jobs, submit
from backtestlab.api.schemas import ExperimentRequest, Job
from backtestlab.services import experiments as svc
from backtestlab.services import results as res

router = APIRouter(tags=["experiments"])


@router.post(
    "/experiments",
    status_code=202,
    response_model=Job,
    summary="Run an experiment: strategies x universes x timeframes x params (background job)",
)
def create_experiment(req: ExperimentRequest, jobs: Jobs) -> Job:
    spec = svc.parse_spec(req.spec)
    plan = svc.build(spec)  # fail fast on unknown strategies / empty matrices
    title = f"experiment {spec.name} ({len(plan.runnable)} jobs)"
    return submit(jobs, "experiment", req.model_dump(mode="json"), title)


@router.post("/experiments/plan", summary="Preview the job matrix of a spec without running it")
def plan_experiment(req: ExperimentRequest) -> dict[str, Any]:
    return svc.plan_summary(svc.parse_spec(req.spec))


@router.get("/experiments", summary="Experiments with their job counts")
def list_experiments() -> list[dict[str, Any]]:
    return svc.list_experiments()


@router.get("/experiments/{exp_id}", summary="Spec, job counts and verdicts of an experiment")
def get_experiment(exp_id: str) -> dict[str, Any]:
    return svc.get_experiment(exp_id)


@router.delete("/experiments/{exp_id}", status_code=204, summary="Delete an experiment")
def delete_experiment(exp_id: str) -> Response:
    svc.delete_experiment(exp_id)
    return Response(status_code=204)


@router.get(
    "/experiments/{exp_id}/leaderboard",
    summary="In-sample vs out-of-sample leaderboard with overfit warnings",
)
def experiment_leaderboard(
    exp_id: str,
    sort: str = "oos_objective",
    top: Annotated[int, Query(ge=0, le=5000)] = 50,
    hide: Annotated[list[str] | None, Query(description="Verdicts to hide.")] = None,
    only: Annotated[list[str] | None, Query(description="Verdicts to show.")] = None,
    strategy: str | None = None,
    universe: str | None = None,
    timeframe: str | None = None,
    min_oos_trades: int = 0,
) -> list[dict[str, Any]]:
    return svc.experiment_leaderboard(
        exp_id,
        sort_by=sort,
        top=top or None,
        hide=hide or (),
        only=only or (),
        strategy=strategy,
        universe=universe,
        timeframe=timeframe,
        min_oos_trades=min_oos_trades,
    )


@router.get(
    "/leaderboard",
    summary="Success rate by strategy x industry / timeframe / sector / year / pattern",
)
def leaderboard(
    group_by: Annotated[
        list[str] | None,
        Query(description="Any of industry, sector, timeframe, segment, year, pattern, symbol."),
    ] = None,
    sort: str = "success_rate",
    min_trades: int = 0,
    latest_only: bool = True,
    top: Annotated[int, Query(ge=0, le=10000)] = 0,
    strategy: Annotated[list[str] | None, Query()] = None,
    industry: Annotated[list[str] | None, Query()] = None,
    timeframe: Annotated[list[str] | None, Query()] = None,
    segment: Annotated[list[str] | None, Query()] = None,
) -> list[dict[str, Any]]:
    return res.leaderboard(
        group_by or ["industry", "timeframe"],
        sort_by=sort,
        min_trades=min_trades,
        latest_only=latest_only,
        top=top or None,
        strategy=strategy,
        industry=industry,
        timeframe=timeframe,
        segment=segment,
    )
