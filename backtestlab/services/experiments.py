"""Batch experiments: plan, run (as a job), list and rank."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from backtestlab.experiments.leaderboard import SORT_KEYS, leaderboard, verdict_counts
from backtestlab.experiments.spec import ExperimentSpec, SpecError
from backtestlab.experiments.store import ExperimentStore
from backtestlab.results.store import ResultsError
from backtestlab.services.common import NotFoundError, ServiceError, clean, get_ctx, records
from backtestlab.services.results import open_store

Progress = Callable[[int, int, str], None]


def store() -> ExperimentStore:
    return ExperimentStore(open_store().engine)


def parse_spec(data: dict[str, Any]) -> ExperimentSpec:
    """Accepts the YAML shape too (``{"experiment": {...}}``)."""
    body = data.get("experiment", data) if isinstance(data, dict) else data
    try:
        return ExperimentSpec.model_validate(body)
    except (ValidationError, SpecError, ValueError) as exc:
        raise ServiceError(f"Invalid experiment spec: {exc}", 422) from exc


def build(spec: ExperimentSpec) -> Any:
    from backtestlab.data.sector_map import SectorMap
    from backtestlab.experiments.plan import build_plan

    ctx = get_ctx()
    try:
        return build_plan(spec, SectorMap(ctx.db), ctx.settings.data_dir)
    except (SpecError, ValueError) as exc:
        raise ServiceError(str(exc), 422) from exc


def plan_summary(spec: ExperimentSpec) -> dict[str, Any]:
    plan = build(spec)
    return clean(
        {
            "experiment_id": spec.experiment_id(),
            "jobs": [
                {
                    "key": j.key,
                    "strategy": j.strategy,
                    "universe": j.universe,
                    "timeframe": j.timeframe,
                    "symbols": len(j.symbols),
                    "combos": j.n_combos,
                    "skip_reason": j.skip_reason,
                }
                for j in plan.jobs
            ],
            "runnable": len(plan.runnable),
            "notes": plan.notes,
        }
    )


def run_experiment(
    spec: ExperimentSpec, *, workers: int = 1, force: bool = False, progress: Progress | None = None
) -> dict[str, Any]:
    from backtestlab.experiments.runner import ExperimentRunner, JobEvent

    plan = build(spec)
    st = store()

    def on_event(e: JobEvent) -> None:
        if progress:
            progress(
                e.index,
                e.total,
                f"{e.job.strategy} {e.job.universe} {e.job.timeframe}: "
                f"{e.status} {e.verdict or ''}",
            )

    summary = ExperimentRunner(st, get_ctx(), workers=workers, force=force, on_event=on_event).run(
        plan
    )
    return clean(
        {
            "experiment_id": summary.experiment_id,
            "ran": summary.ran,
            "cached": summary.cached,
            "already_done": summary.already_done,
            "failed": summary.failed,
            "elapsed_s": summary.elapsed_s,
        }
    )


def list_experiments() -> list[dict[str, Any]]:
    return clean(store().experiments())


def resolve(exp_id: str) -> str:
    try:
        return store().resolve(exp_id)
    except ResultsError as exc:
        raise NotFoundError(str(exc)) from exc


def get_experiment(exp_id: str) -> dict[str, Any]:
    st = store()
    rid = resolve(exp_id)
    jobs = st.jobs(rid)
    return clean(
        {
            "id": rid,
            "spec": st.spec(rid),
            "counts": st.counts(rid),
            "verdicts": verdict_counts(jobs),
            "jobs": [
                {
                    k: j.get(k)
                    for k in ("key", "strategy", "universe", "timeframe", "status", "error")
                }
                for j in jobs
            ],
        }
    )


def experiment_leaderboard(
    exp_id: str,
    *,
    sort_by: str = "oos_objective",
    top: int | None = None,
    **filters: Any,
) -> list[dict[str, Any]]:
    st = store()
    rid = resolve(exp_id)
    try:
        board = leaderboard(st.jobs(rid), sort_by=sort_by, top=top, **filters)
    except ValueError as exc:
        raise ServiceError(f"{exc}. Sort keys: {', '.join(SORT_KEYS)}", 422) from exc
    return records(board)


def delete_experiment(exp_id: str) -> None:
    store().delete(resolve(exp_id))
