"""Response models for the API (request models live with their services)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class JobProgress(BaseModel):
    done: int = 0
    total: int = 0
    message: str = ""


class Job(BaseModel):
    id: str
    kind: str
    title: str = ""
    status: str = Field(description="QUEUED | RUNNING | DONE | FAILED | INTERRUPTED")
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    progress: JobProgress = Field(default_factory=JobProgress)
    result: Any = None
    error: str | None = None


class Health(BaseModel):
    status: str
    version: str
    data_dir: str
    job_mode: str


class ExperimentRequest(BaseModel):
    spec: dict[str, Any] = Field(description="An experiment spec (the YAML shape, as JSON).")
    workers: int = Field(default=1, ge=1, le=16, description="Jobs run in parallel.")
    force: bool = Field(default=False, description="Recompute everything, ignore the cache.")


class KiteSessionRequest(BaseModel):
    token_or_url: str = Field(description="The request_token, or the whole redirect URL.")


class InstrumentsSyncRequest(BaseModel):
    exchanges: list[str] | None = Field(default=None, examples=[["NSE", "NFO"]])
