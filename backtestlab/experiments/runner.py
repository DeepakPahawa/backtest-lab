"""The job queue: run an experiment plan with progress, resumability and config-hash caching.

* **Resume**: the experiment id derives from the spec, so running the same spec again picks up
  where it stopped (Ctrl-C leaves the interrupted job ``PENDING`` again).
* **Skip**: a job whose config hash matches a finished job anywhere in the results database is
  ``CACHED`` (its result copied), unless ``force``.
* **Failures** are recorded per job and do not stop the others; ``--retry`` runs them again.
* **Parallel**: ``workers > 1`` runs jobs in worker processes; the main process writes results.
"""

from __future__ import annotations

import time
import traceback
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from backtestlab.experiments import store as st
from backtestlab.experiments.execute import DataProvider, execute_job
from backtestlab.experiments.plan import ExperimentPlan, JobPlan
from backtestlab.experiments.spec import ExperimentSpec


@dataclass(frozen=True)
class JobEvent:
    index: int
    total: int
    job: JobPlan
    status: str
    elapsed_s: float
    verdict: str | None = None
    message: str = ""
    eta_s: float | None = None


@dataclass
class RunSummary:
    experiment_id: str
    counts: dict[str, int] = field(default_factory=dict)
    ran: int = 0
    cached: int = 0
    failed: int = 0
    already_done: int = 0
    interrupted: bool = False
    elapsed_s: float = 0.0


EventFn = Callable[[JobEvent], None]


class ExperimentRunner:
    def __init__(
        self,
        store: st.ExperimentStore,
        ctx: Any,
        *,
        workers: int = 1,
        force: bool = False,
        on_event: EventFn | None = None,
        on_step: Callable[[str], None] | None = None,
    ) -> None:
        self.store = store
        self.ctx = ctx
        self.workers = max(1, workers)
        self.force = force
        self.on_event = on_event or (lambda _e: None)
        self.on_step = on_step

    # ------------------------------------------------------------------ run

    def run(
        self, plan: ExperimentPlan, *, fresh: bool = False, retry_failed: bool = True
    ) -> RunSummary:
        spec = plan.spec
        t0 = time.monotonic()
        exp_id = self.store.begin(plan, fresh=fresh or self.force)
        rows = {r["key"]: r for r in self.store.jobs(exp_id)}
        retry = st.RETRY if retry_failed else (st.PENDING, st.RUNNING, st.NO_DATA)
        todo = [j for j in plan.jobs if rows[j.key]["status"] in retry]
        summary = RunSummary(exp_id, already_done=len(plan.jobs) - len(todo))
        durations: list[float] = []
        done = 0

        def finished(job: JobPlan, status: str, took: float, verdict: str | None, msg: str) -> None:
            nonlocal done
            done += 1
            eta = None
            if durations:
                eta = (sum(durations) / len(durations)) * (len(todo) - done) / self.workers
            self.on_event(JobEvent(done, len(todo), job, status, took, verdict, msg, eta))

        pending: list[JobPlan] = []
        for job in todo:
            hit = None if self.force else self.store.cached(job.config_hash)
            if hit is not None:
                self.store.finish_job(
                    rows[job.key]["id"], st.CACHED, result=hit["result"], cached_from=hit["id"]
                )
                summary.cached += 1
                finished(
                    job, st.CACHED, 0.0, (hit["result"] or {}).get("verdict"), "same config hash"
                )
            else:
                pending.append(job)

        try:
            if self.workers > 1 and len(pending) > 1:
                self._run_parallel(spec, pending, rows, summary, durations, finished)
            else:
                self._run_serial(spec, pending, rows, summary, durations, finished)
        except KeyboardInterrupt:
            self.store.reset_running(exp_id)
            self.store.set_status(exp_id, "INTERRUPTED")
            summary.interrupted = True
            summary.counts = self.store.counts(exp_id)
            summary.elapsed_s = time.monotonic() - t0
            raise
        summary.counts = self.store.counts(exp_id)
        unfinished = sum(summary.counts.get(s, 0) for s in (st.PENDING, st.RUNNING))
        self.store.set_status(exp_id, "COMPLETED" if not unfinished else "INTERRUPTED")
        summary.elapsed_s = time.monotonic() - t0
        return summary

    # ------------------------------------------------------------------ serial

    def _run_serial(  # noqa: PLR0917
        self,
        spec: ExperimentSpec,
        jobs: list[JobPlan],
        rows: dict[str, dict[str, Any]],
        summary: RunSummary,
        durations: list[float],
        finished: Callable[..., None],
    ) -> None:
        data = DataProvider(self.ctx, spec.exchange.value)
        for job in jobs:
            row_id = rows[job.key]["id"]
            self.store.start_job(row_id)
            t = time.monotonic()
            try:
                result = execute_job(spec, job, data, self.on_step)
                error = None
            except Exception:
                result, error = None, traceback.format_exc()
            self._record(
                row_id, job, result, error, time.monotonic() - t, summary, durations, finished
            )

    # ------------------------------------------------------------------ parallel

    def _run_parallel(  # noqa: PLR0917
        self,
        spec: ExperimentSpec,
        jobs: list[JobPlan],
        rows: dict[str, dict[str, Any]],
        summary: RunSummary,
        durations: list[float],
        finished: Callable[..., None],
    ) -> None:
        payload = spec.model_dump(mode="json")
        with ProcessPoolExecutor(max_workers=self.workers, initializer=_worker_init) as pool:
            futures: dict[Future[tuple[dict[str, Any] | None, str | None, float]], JobPlan] = {}
            for job in jobs:
                self.store.start_job(rows[job.key]["id"])
                futures[pool.submit(_worker_run, payload, job)] = job
            try:
                for fut in as_completed(futures):
                    job = futures[fut]
                    try:
                        result, error, took = fut.result()
                    except Exception:  # a crashed worker process
                        result, error, took = None, traceback.format_exc(), 0.0
                    self._record(
                        rows[job.key]["id"], job, result, error, took, summary, durations, finished
                    )
            except KeyboardInterrupt:
                for f in futures:
                    f.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
                raise

    # ------------------------------------------------------------------ results

    def _record(  # noqa: PLR0917
        self,
        row_id: int,
        job: JobPlan,
        result: dict[str, Any] | None,
        error: str | None,
        took: float,
        summary: RunSummary,
        durations: list[float],
        finished: Callable[..., None],
    ) -> None:
        if error is not None or result is None:
            self.store.finish_job(row_id, st.FAILED, error=error, duration_s=took)
            summary.failed += 1
            last = (error or "").strip().splitlines()[-1] if error else "failed"
            finished(job, st.FAILED, took, "ERROR", last)
            return
        if result.get("status") == "no_data":
            self.store.finish_job(
                row_id, st.NO_DATA, result=result, reason=result.get("reason", ""), duration_s=took
            )
            finished(job, st.NO_DATA, took, "NO DATA", result.get("reason", ""))
            return
        self.store.finish_job(row_id, st.DONE, result=result, duration_s=took)
        summary.ran += 1
        durations.append(took)
        finished(job, st.DONE, took, result.get("verdict"), "")


# --------------------------------------------------------------------------- worker processes

_WORKER: dict[str, Any] = {}


def _worker_init() -> None:
    from backtestlab.cli.data_cmds import Ctx
    from backtestlab.core import registry
    from backtestlab.settings import get_settings

    settings = get_settings()
    if settings.plugins_dir is not None:
        registry.add_plugin_dir(settings.plugins_dir)
    _WORKER["ctx"] = Ctx(settings)
    _WORKER["data"] = {}


def _worker_run(
    spec_payload: dict[str, Any], job: JobPlan
) -> tuple[dict[str, Any] | None, str | None, float]:
    t = time.monotonic()
    try:
        spec = ExperimentSpec.model_validate(spec_payload)
        data: DataProvider = _WORKER["data"].setdefault(
            spec.exchange.value, DataProvider(_WORKER["ctx"], spec.exchange.value)
        )
        return execute_job(spec, job, data), None, time.monotonic() - t
    except Exception:
        return None, traceback.format_exc(), time.monotonic() - t
