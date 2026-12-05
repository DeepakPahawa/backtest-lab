"""Job status polling."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from backtestlab.api.routes.deps import Jobs
from backtestlab.api.schemas import Job

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("", response_model=list[Job], summary="Recent jobs, newest first")
def list_jobs(jobs: Jobs, kind: str | None = None, limit: int = 50) -> list[Job]:
    return [Job.model_validate(j) for j in jobs.list(kind, limit)]


@router.get("/{job_id}", response_model=Job, summary="One job's status, progress and result")
def get_job(job_id: str, jobs: Jobs) -> Job:
    state = jobs.get(job_id)
    if state is None:
        raise HTTPException(404, f"No job {job_id!r}")
    return Job.model_validate(state)
