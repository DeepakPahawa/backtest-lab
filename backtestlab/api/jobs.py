"""Background jobs: a small process pool plus one JSON file per job for status polling.

Heavy work (fetching, backtests, scans, experiments) runs in worker *processes* so it never
blocks the API and uses more than one core. A job's state lives in
``DATA_DIR/jobs/<id>.json``; the worker updates progress there and the API reads it back, so
status survives an API restart (jobs that were running then show as INTERRUPTED).
"""

from __future__ import annotations

import json
import multiprocessing
import os
import threading
import traceback
import uuid
from concurrent.futures import Executor, Future, ProcessPoolExecutor, ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

QUEUED, RUNNING, DONE, FAILED, INTERRUPTED = "QUEUED", "RUNNING", "DONE", "FAILED", "INTERRUPTED"
FINAL = {DONE, FAILED, INTERRUPTED}
KINDS = ("backtest", "fetch", "instruments_sync", "experiment", "pattern_scan")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def write_job(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, default=str))
    os.replace(tmp, path)


def read_job(path: Path) -> dict[str, Any] | None:
    try:
        out: dict[str, Any] = json.loads(path.read_text())
        return out
    except (FileNotFoundError, ValueError):
        return None


class JobReporter:
    """What a worker uses to publish progress and its final state."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.state = read_job(path) or {}

    def start(self) -> None:
        self.state |= {"status": RUNNING, "started_at": _now()}
        write_job(self.path, self.state)

    def progress(self, done: int, total: int, message: str = "") -> None:
        self.state["progress"] = {"done": done, "total": total, "message": message}
        write_job(self.path, self.state)

    def finish(self, result: Any) -> None:
        self.state |= {"status": DONE, "finished_at": _now(), "result": result}
        write_job(self.path, self.state)

    def fail(self, error: str, status: int | None = None) -> None:
        self.state |= {
            "status": FAILED,
            "finished_at": _now(),
            "error": error,
            "http_status": status,
        }
        write_job(self.path, self.state)


def execute(kind: str, payload: dict[str, Any], path: str) -> None:
    """Worker entry point (runs in a pool process): dispatch ``kind`` and record the outcome."""
    from backtestlab.log import configure_logging
    from backtestlab.services.common import ServiceError
    from backtestlab.settings import get_settings

    configure_logging(get_settings().log_level, get_settings().log_format)
    rep = JobReporter(Path(path))
    rep.start()
    try:
        rep.finish(_dispatch(kind, payload, rep.progress))
    except ServiceError as exc:
        rep.fail(str(exc), exc.status)
    except Exception as exc:
        rep.fail(f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=6)}")


def _dispatch(kind: str, payload: dict[str, Any], progress: Any) -> Any:
    if kind == "backtest":
        from backtestlab.services.backtests import BacktestRequest, run_backtests

        return run_backtests(BacktestRequest.model_validate(payload), progress)
    if kind == "fetch":
        from backtestlab.services.data import FetchRequest, run_fetch

        return run_fetch(FetchRequest.model_validate(payload), progress)
    if kind == "instruments_sync":
        from backtestlab.services.data import run_instruments_sync

        return run_instruments_sync(payload.get("exchanges"))
    if kind == "experiment":
        from backtestlab.services.experiments import parse_spec, run_experiment

        return run_experiment(
            parse_spec(payload["spec"]),
            workers=int(payload.get("workers", 1)),
            force=bool(payload.get("force", False)),
            progress=progress,
        )
    if kind == "pattern_scan":
        from backtestlab.services.patterns import PatternScanRequest, run_scan

        return run_scan(PatternScanRequest.model_validate(payload), progress)
    raise ValueError(f"Unknown job kind {kind!r}")


class JobManager:
    """Submits jobs to a process pool and reads their state files back."""

    def __init__(self, directory: Path, workers: int = 2, mode: str = "process") -> None:
        self.dir = directory
        self.workers = workers
        self.mode = mode
        self._pool: Executor | None = None
        self._lock = threading.Lock()
        self._active: set[str] = set()

    def _executor(self) -> Executor:
        with self._lock:
            if self._pool is None:
                self._pool = (
                    ThreadPoolExecutor(max_workers=self.workers)
                    if self.mode == "thread"
                    else ProcessPoolExecutor(
                        max_workers=self.workers, mp_context=multiprocessing.get_context("spawn")
                    )
                )
            return self._pool

    def path(self, job_id: str) -> Path:
        return self.dir / f"{job_id}.json"

    def submit(self, kind: str, payload: dict[str, Any], title: str = "") -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError(f"Unknown job kind {kind!r}")
        job_id = uuid.uuid4().hex[:12]
        state = {
            "id": job_id,
            "kind": kind,
            "title": title or kind,
            "status": QUEUED,
            "created_at": _now(),
            "progress": {"done": 0, "total": 0, "message": "queued"},
        }
        write_job(self.path(job_id), state)
        self._active.add(job_id)  # before submit: a fast job must not look orphaned
        future = self._executor().submit(execute, kind, payload, str(self.path(job_id)))
        future.add_done_callback(partial(self._finished, job_id))
        return state

    def _finished(self, job_id: str, future: Future[None]) -> None:
        """A worker that died (pool broken, killed) never wrote its final state."""
        self._active.discard(job_id)
        state = read_job(self.path(job_id))
        if state and state["status"] not in FINAL:
            exc = future.exception()
            JobReporter(self.path(job_id)).fail(f"Worker died: {exc!r}" if exc else "Worker died")

    def get(self, job_id: str) -> dict[str, Any] | None:
        state = read_job(self.path(job_id))
        if state and state["status"] not in FINAL and job_id not in self._active:
            state["status"] = INTERRUPTED  # left over from an earlier API process
            state["error"] = "The API restarted while this job was running."
        return state

    def list(self, kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        files = sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        out = []
        for p in files:
            state = self.get(p.stem)
            if state and (kind is None or state["kind"] == kind):
                out.append(state)
            if len(out) >= limit:
                break
        return out

    def shutdown(self) -> None:
        with self._lock:
            if self._pool is not None:
                self._pool.shutdown(wait=False, cancel_futures=True)
                self._pool = None
