"""Append-only record of every job attempt (``DATA_DIR/schedule/runs.jsonl``)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

Status = Literal["OK", "FAILED", "SKIPPED"]
"""``SKIPPED``: not attempted for a reason that may clear up (no Kite session yet)."""


@dataclass(frozen=True)
class Attempt:
    job: str
    slot: date
    """The trading day this attempt is for (a job runs once per slot, retries aside)."""
    started: datetime
    finished: datetime
    status: Status
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        d = asdict(self)
        d["slot"] = self.slot.isoformat()
        d["started"] = self.started.isoformat()
        d["finished"] = self.finished.isoformat()
        return json.dumps(d, default=str)

    @classmethod
    def from_json(cls, line: str) -> Attempt:
        d = json.loads(line)
        return cls(
            job=d["job"],
            slot=date.fromisoformat(d["slot"]),
            started=datetime.fromisoformat(d["started"]),
            finished=datetime.fromisoformat(d["finished"]),
            status=d["status"],
            message=d.get("message", ""),
            detail=d.get("detail") or {},
        )


class RunLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, attempt: Attempt) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(attempt.to_json() + "\n")

    def __iter__(self) -> Iterator[Attempt]:
        if not self.path.exists():
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    yield Attempt.from_json(line)
                except (ValueError, KeyError):
                    continue  # a torn last line after a crash must not stop the scheduler

    def for_slot(self, job: str, slot: date) -> list[Attempt]:
        return [a for a in self if a.job == job and a.slot == slot]

    def recent(self, limit: int = 20, job: str | None = None) -> list[Attempt]:
        rows = [a for a in self if job is None or a.job == job]
        return rows[-limit:]
