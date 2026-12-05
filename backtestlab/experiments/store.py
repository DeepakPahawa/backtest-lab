"""Persistence for experiments and their job queue (tables in the results database).

An experiment's id comes from its spec hash, so running the same spec again *resumes* it:
finished jobs stay, ``PENDING`` / ``FAILED`` / ``NO_DATA`` jobs and jobs left ``RUNNING`` by a
crash or Ctrl-C run again. A job whose config hash matches a finished job in any experiment
is not recomputed (``CACHED``).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from backtestlab.data.timeutil import now_ist
from backtestlab.experiments.plan import ExperimentPlan
from backtestlab.results.schema import ExperimentJobRow, ExperimentRow
from backtestlab.results.store import ResultsError, git_commit, utc

PENDING, RUNNING, DONE, CACHED = "PENDING", "RUNNING", "DONE", "CACHED"
FAILED, NO_DATA, SKIPPED = "FAILED", "NO_DATA", "SKIPPED"
FINISHED = (DONE, CACHED)
RETRY = (PENDING, RUNNING, FAILED, NO_DATA)
"""Statuses a resumed experiment runs again."""


class ExperimentStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # ------------------------------------------------------------------ experiments

    def begin(self, plan: ExperimentPlan, *, fresh: bool = False) -> str:
        """Create the experiment (or reopen it) and make sure every job has a row."""
        spec = plan.spec
        exp_id = spec.experiment_id()
        now = utc(now_ist())
        with Session(self.engine) as s, s.begin():
            exp = s.get(ExperimentRow, exp_id)
            if exp is None:
                s.add(
                    ExperimentRow(
                        id=exp_id,
                        name=spec.name,
                        spec_hash=spec.spec_hash(),
                        spec=spec.model_dump(mode="json"),
                        status=RUNNING,
                        created_at=now,
                        updated_at=now,
                        git_commit=git_commit(),
                    )
                )
            else:
                exp.status = RUNNING
                exp.updated_at = now
            s.flush()
            rows = {
                r.job_key: r
                for r in s.scalars(
                    select(ExperimentJobRow).where(ExperimentJobRow.experiment_id == exp_id)
                )
            }
            for j in plan.jobs:
                row = rows.get(j.key)
                status = SKIPPED if j.skip_reason else PENDING
                if row is None:
                    s.add(
                        ExperimentJobRow(
                            experiment_id=exp_id,
                            job_key=j.key,
                            strategy=j.strategy,
                            universe=j.universe,
                            timeframe=j.timeframe,
                            config_hash=j.config_hash,
                            status=status,
                            reason=j.skip_reason or "",
                        )
                    )
                elif row.config_hash != j.config_hash or fresh:
                    # strategy code / data window changed since: the old answer is stale
                    row.config_hash = j.config_hash
                    row.status = status
                    row.reason = j.skip_reason or ""
                    row.result = None
                    row.error = None
                    row.cached_from = None
                elif row.status == RUNNING:
                    row.status = PENDING  # an interrupted run
        return exp_id

    def set_status(self, exp_id: str, status: str) -> None:
        with Session(self.engine) as s, s.begin():
            s.execute(
                update(ExperimentRow)
                .where(ExperimentRow.id == exp_id)
                .values(status=status, updated_at=utc(now_ist()))
            )

    def resolve(self, prefix: str) -> str:
        """An experiment id from an unambiguous prefix (or a name's latest experiment)."""
        with Session(self.engine) as s:
            ids = list(
                s.scalars(select(ExperimentRow.id).where(ExperimentRow.id.like(f"{prefix}%")))
            )
            if not ids:
                ids = list(
                    s.scalars(
                        select(ExperimentRow.id)
                        .where(ExperimentRow.name == prefix)
                        .order_by(ExperimentRow.created_at.desc())
                    )
                )[:1]
        exact = [i for i in ids if i == prefix]
        if exact:
            return exact[0]
        if not ids:
            raise ResultsError(
                f"No experiment matches {prefix!r}; see `backtestlab experiment list`"
            )
        if len(ids) > 1:
            raise ResultsError(f"{prefix!r} matches {len(ids)} experiments: {', '.join(ids[:5])}")
        return ids[0]

    def experiments(self) -> list[dict[str, Any]]:
        with Session(self.engine) as s:
            rows = s.scalars(select(ExperimentRow).order_by(ExperimentRow.created_at.desc())).all()
            counts: dict[str, dict[str, int]] = {}
            for exp_id, status, n in s.execute(
                select(
                    ExperimentJobRow.experiment_id, ExperimentJobRow.status, func.count()
                ).group_by(ExperimentJobRow.experiment_id, ExperimentJobRow.status)
            ):
                counts.setdefault(exp_id, {})[status] = n
            return [
                {
                    "id": r.id,
                    "name": r.name,
                    "status": r.status,
                    "created_at": r.created_at,
                    "updated_at": r.updated_at,
                    "jobs": counts.get(r.id, {}),
                    "git_commit": r.git_commit,
                }
                for r in rows
            ]

    def spec(self, exp_id: str) -> dict[str, Any]:
        with Session(self.engine) as s:
            row = s.get(ExperimentRow, exp_id)
            if row is None:
                raise ResultsError(f"No experiment {exp_id!r}")
            return dict(row.spec)

    def delete(self, exp_id: str) -> None:
        with Session(self.engine) as s, s.begin():
            row = s.get(ExperimentRow, exp_id)
            if row is not None:
                s.delete(row)

    # ------------------------------------------------------------------ jobs

    def jobs(self, exp_id: str, statuses: Iterable[str] | None = None) -> list[dict[str, Any]]:
        q = select(ExperimentJobRow).where(ExperimentJobRow.experiment_id == exp_id)
        if statuses is not None:
            q = q.where(ExperimentJobRow.status.in_(list(statuses)))
        with Session(self.engine) as s:
            return [_job(r) for r in s.scalars(q.order_by(ExperimentJobRow.id))]

    def job(self, exp_id: str, key: str) -> dict[str, Any]:
        with Session(self.engine) as s:
            row = s.scalar(
                select(ExperimentJobRow).where(
                    ExperimentJobRow.experiment_id == exp_id, ExperimentJobRow.job_key == key
                )
            )
            if row is None:
                raise ResultsError(f"No job {key!r} in experiment {exp_id}")
            return _job(row)

    def counts(self, exp_id: str) -> dict[str, int]:
        with Session(self.engine) as s:
            rows = s.execute(
                select(ExperimentJobRow.status, func.count())
                .where(ExperimentJobRow.experiment_id == exp_id)
                .group_by(ExperimentJobRow.status)
            )
            return {status: int(n) for status, n in rows}

    def cached(self, config_hash: str) -> dict[str, Any] | None:
        """A finished job (any experiment) with this config hash and a usable result."""
        with Session(self.engine) as s:
            row = s.scalar(
                select(ExperimentJobRow)
                .where(
                    ExperimentJobRow.config_hash == config_hash,
                    ExperimentJobRow.status.in_(FINISHED),
                    ExperimentJobRow.result.is_not(None),
                )
                .order_by(ExperimentJobRow.finished_at.desc())
                .limit(1)
            )
            return _job(row) if row is not None else None

    def start_job(self, job_id: int) -> None:
        with Session(self.engine) as s, s.begin():
            s.execute(
                update(ExperimentJobRow)
                .where(ExperimentJobRow.id == job_id)
                .values(status=RUNNING, started_at=utc(now_ist()), error=None)
            )

    def finish_job(
        self,
        job_id: int,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        reason: str = "",
        error: str | None = None,
        duration_s: float | None = None,
        cached_from: int | None = None,
    ) -> None:
        with Session(self.engine) as s, s.begin():
            s.execute(
                update(ExperimentJobRow)
                .where(ExperimentJobRow.id == job_id)
                .values(
                    status=status,
                    result=result,
                    reason=reason,
                    error=error,
                    duration_s=duration_s,
                    cached_from=cached_from,
                    finished_at=utc(now_ist()),
                )
            )

    def reset_running(self, exp_id: str) -> int:
        """Put jobs left ``RUNNING`` (Ctrl-C, crash) back to ``PENDING``."""
        with Session(self.engine) as s, s.begin():
            res = s.execute(
                update(ExperimentJobRow)
                .where(ExperimentJobRow.experiment_id == exp_id, ExperimentJobRow.status == RUNNING)
                .values(status=PENDING)
            )
            return int(getattr(res, "rowcount", 0) or 0)


def _job(r: ExperimentJobRow) -> dict[str, Any]:
    return {
        "id": r.id,
        "experiment_id": r.experiment_id,
        "key": r.job_key,
        "strategy": r.strategy,
        "universe": r.universe,
        "timeframe": r.timeframe,
        "config_hash": r.config_hash,
        "status": r.status,
        "reason": r.reason,
        "result": r.result,
        "error": r.error,
        "cached_from": r.cached_from,
        "started_at": _dt(r.started_at),
        "finished_at": _dt(r.finished_at),
        "duration_s": r.duration_s,
    }


def _dt(v: datetime | None) -> datetime | None:
    return v
