"""``backtestlab schedule ...``: the daily maintenance jobs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import _ctx

if TYPE_CHECKING:
    from backtestlab.scheduler import Scheduler

schedule_app = typer.Typer(
    help="Daily jobs: instrument sync, candle update, option-chain capture.", no_args_is_help=True
)


def _scheduler() -> Scheduler:
    from backtestlab.scheduler import RunLog, Scheduler, build_jobs

    ctx = _ctx()
    cfg = ctx.settings.schedule
    return Scheduler(
        build_jobs(ctx.settings),
        ctx.calendar,
        RunLog(ctx.settings.data_dir / "schedule" / "runs.jsonl"),
        retries=cfg.retries,
        retry_minutes=cfg.retry_minutes,
    )


@schedule_app.command("list")
@handle_errors
def list_jobs() -> None:
    """The jobs, when each is next due (IST) and how its last run went."""
    from backtestlab.data.timeutil import now_ist
    from backtestlab.scheduler.scheduler import next_run

    sched = _scheduler()
    now = now_ist()
    for job in sched.jobs:
        last = sched.runlog.recent(1, job.name)
        state = f"{last[0].status} {last[0].slot} {last[0].message[:60]}" if last else "never run"
        due = next_run(job, now, sched.calendar)
        typer.echo(f"{job.name:<18} {job.at:%H:%M} IST  next {due:%a %Y-%m-%d}  last: {state}")
        typer.echo(f"  {job.description}")


@schedule_app.command("run")
@handle_errors
def run_job(
    name: Annotated[str, typer.Argument(help="instruments_sync | candle_update | options_capture")],
) -> None:
    """Run one job now (needs a Kite login), whatever the time."""
    sched = _scheduler()
    job = next((j for j in sched.jobs if j.name == name), None)
    if job is None:
        fail(f"Unknown job {name!r}. Jobs: {', '.join(j.name for j in sched.jobs)}")
    attempt = sched.run_job(job)
    color = typer.colors.GREEN if attempt.status == "OK" else typer.colors.RED
    typer.secho(f"{job.name}: {attempt.status} {attempt.message}", fg=color)
    raise typer.Exit(0 if attempt.status == "OK" else 1)


@schedule_app.command("serve")
@handle_errors
def serve(
    once: Annotated[
        bool, typer.Option("--once", help="Run what is due now, then exit (for cron / CronJob).")
    ] = False,
) -> None:
    """Run the jobs every trading day at their IST times, retrying while Kite is logged out.

    The Kite token expires about 06:00 IST, so log in once a day (dashboard or
    `backtestlab kite login`) before the first job's time; a job without a session is retried
    every `SCHEDULE__RETRY_MINUTES` until it succeeds or runs out of retries.
    """
    sched = _scheduler()
    if once:
        results = sched.run_pending()
        for a in results:
            typer.echo(f"{a.job}: {a.status} {a.message}")
        if not results:
            typer.echo("Nothing due.")
        raise typer.Exit(1 if any(a.status == "FAILED" for a in results) else 0)
    try:
        sched.serve()
    except KeyboardInterrupt:
        typer.echo("stopped")


@schedule_app.command("history")
@handle_errors
def history(
    limit: Annotated[int, typer.Option(help="Most recent attempts.")] = 20,
    job: Annotated[str | None, typer.Option(help="Only this job.")] = None,
) -> None:
    """Recent job attempts (newest last)."""
    sched = _scheduler()
    rows = sched.runlog.recent(limit, job)
    if not rows:
        typer.echo("No runs recorded yet.")
    for a in rows:
        typer.echo(f"{a.started:%Y-%m-%d %H:%M} {a.job:<18} {a.status:<8} {a.message[:80]}")
