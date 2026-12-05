"""Shared route helpers."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, Request

from backtestlab.api.jobs import JobManager
from backtestlab.api.schemas import Job


def job_manager(request: Request) -> JobManager:
    manager: JobManager = request.app.state.jobs
    return manager


Jobs = Annotated[JobManager, Depends(job_manager)]


def submit(jobs: JobManager, kind: str, payload: dict[str, Any], title: str) -> Job:
    return Job.model_validate(jobs.submit(kind, payload, title))
