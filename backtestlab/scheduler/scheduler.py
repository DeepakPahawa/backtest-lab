"""When jobs are due and how they retry. Pure logic over an injected clock and run log, so the
whole schedule is testable without sleeping or Kite."""

from __future__ import annotations

import time as _time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from backtestlab.core.market import IST
from backtestlab.data.calendar import TradingCalendar
from backtestlab.data.timeutil import now_ist
from backtestlab.log import get_logger
from backtestlab.scheduler.jobs import JobSpec, NotReadyError
from backtestlab.scheduler.runlog import Attempt, RunLog, Status

log = get_logger(__name__)


def due_slot(job: JobSpec, now: datetime, calendar: TradingCalendar) -> date | None:
    """The trading day whose run is due: today, once ``job.at`` has passed on a trading day.
    ``None`` on holidays / weekends and before the job's time."""
    local = now.astimezone(IST)
    if not calendar.is_trading_day(local.date()) or local.time() < job.at:
        return None
    return local.date()


def next_run(job: JobSpec, now: datetime, calendar: TradingCalendar) -> datetime:
    """The next trading-day time strictly after ``now`` at which ``job`` becomes due."""
    local = now.astimezone(IST)
    day = local.date()
    if local.time() >= job.at:
        day += timedelta(days=1)
    for _ in range(14):
        if calendar.is_trading_day(day):
            return datetime.combine(day, job.at, tzinfo=IST)
        day += timedelta(days=1)
    raise ValueError("no trading day within 14 days: is the holiday calendar right?")


class Scheduler:
    def __init__(
        self,
        jobs: list[JobSpec],
        calendar: TradingCalendar,
        runlog: RunLog,
        *,
        retries: int = 4,
        retry_minutes: int = 15,
        clock: Callable[[], datetime] = now_ist,
    ) -> None:
        self.jobs = jobs
        self.calendar = calendar
        self.runlog = runlog
        self.retries = retries
        self.retry_after = timedelta(minutes=retry_minutes)
        self.clock = clock
        self._last_start: dict[str, datetime] = {}
        """Last start of each repeating job, so frequent jobs need not re-read the run log."""

    # ---- decisions

    def should_run(self, job: JobSpec, now: datetime) -> date | None:
        """The slot to run for ``job`` right now, or ``None``. A job runs once per trading
        day (also late, so a restart after the due time catches up), retries after a
        failure or a missing Kite login up to ``retries`` times, ``retry_after`` apart.
        A repeating job runs every ``job.every`` inside its window, whatever the outcome."""
        slot = due_slot(job, now, self.calendar)
        if slot is None:
            return None
        if job.every is not None:
            return slot if self._repeat_due(job, slot, now) else None
        attempts = self.runlog.for_slot(job.name, slot)
        if any(a.status == "OK" for a in attempts):
            return None
        if len(attempts) > self.retries:
            return None
        if attempts and now < attempts[-1].finished + self.retry_after:
            return None
        return slot

    def next_wake(self, now: datetime) -> datetime:
        """When to look again: the earliest of each job's next due time or retry time."""
        wakes: list[datetime] = []
        for job in self.jobs:
            if job.every is not None:
                wakes.append(self._next_repeat(job, now))
                continue
            slot = due_slot(job, now, self.calendar)
            attempts = self.runlog.for_slot(job.name, slot) if slot else []
            if slot and not any(a.status == "OK" for a in attempts):
                if len(attempts) > self.retries:
                    wakes.append(next_run(job, now, self.calendar))
                elif attempts:
                    wakes.append(max(now, attempts[-1].finished + self.retry_after))
                else:
                    wakes.append(now)
            else:
                wakes.append(next_run(job, now, self.calendar))
        return min(wakes)

    def _repeat_due(self, job: JobSpec, slot: date, now: datetime) -> bool:
        assert job.every is not None
        if job.until is not None and now.astimezone(IST).time() > job.until:
            return False
        last = self._last_started(job, slot)
        return last is None or now >= last + job.every

    def _last_started(self, job: JobSpec, slot: date) -> datetime | None:
        last = self._last_start.get(job.name)
        if last is None or last.astimezone(IST).date() != slot:
            attempts = self.runlog.for_slot(job.name, slot)
            last = attempts[-1].started if attempts else None
            if last is not None:
                self._last_start[job.name] = last
        return last if last is not None and last.astimezone(IST).date() == slot else None

    def _next_repeat(self, job: JobSpec, now: datetime) -> datetime:
        assert job.every is not None
        slot = due_slot(job, now, self.calendar)
        local = now.astimezone(IST)
        if slot is not None and (job.until is None or local.time() <= job.until):
            last = self._last_started(job, slot)
            return max(now, last + job.every) if last is not None else now
        if self.calendar.is_trading_day(local.date()) and local.time() < job.at:
            return datetime.combine(local.date(), job.at, tzinfo=IST)
        return next_run(job, now, self.calendar)

    # ---- running

    def run_job(self, job: JobSpec, slot: date | None = None) -> Attempt:
        started = self.clock()
        slot = slot or started.astimezone(IST).date()
        status: Status
        detail: dict[str, Any] = {}
        try:
            detail = job.run()
            status, message = "OK", "ok"
        except NotReadyError as exc:
            status, message = "SKIPPED", str(exc)
        except Exception as exc:  # a job must never take the scheduler down
            status, message = "FAILED", f"{type(exc).__name__}: {exc}"
            log.exception("scheduled_job_failed", job=job.name)
        attempt = Attempt(
            job=job.name,
            slot=slot,
            started=started,
            finished=self.clock(),
            status=status,
            message=message,
            detail=detail,
        )
        self.runlog.append(attempt)
        if job.every is not None:
            self._last_start[job.name] = started
        log.info("scheduled_job", job=job.name, status=status, message=message[:200])
        return attempt

    def run_pending(self) -> list[Attempt]:
        """Run every job that is due now, in time order."""
        out = []
        for job in self.jobs:
            now = self.clock()
            slot = self.should_run(job, now)
            if slot is not None:
                out.append(self.run_job(job, slot))
        return out

    def serve(
        self,
        *,
        poll_seconds: float = 30.0,
        sleep: Callable[[float], None] = _time.sleep,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> None:
        """Run forever: check what is due, run it, sleep until the next wake-up."""
        log.info(
            "scheduler_started",
            jobs=[(j.name, j.at.strftime("%H:%M")) for j in self.jobs],
        )
        while not should_stop():
            self.run_pending()
            now = self.clock()
            wait = (self.next_wake(now) - now).total_seconds()
            sleep(min(max(wait, 1.0), poll_seconds * 20))
