"""The scheduled jobs. Each runs the same service code the API and CLI use and returns a
small JSON-able summary; raise :class:`NotReadyError` when it cannot run *yet* (no Kite login)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import time, timedelta
from typing import Any

from backtestlab.core.enums import Exchange
from backtestlab.settings import ScheduleSettings, Settings


class NotReadyError(RuntimeError):
    """The job could not start and should be retried later (not a failure of the job)."""


@dataclass(frozen=True)
class JobSpec:
    name: str
    at: time
    """IST wall-clock time on a trading day, after which the job is due."""
    run: Callable[[], dict[str, Any]]
    description: str
    every: timedelta | None = None
    """Repeat every ``every`` from ``at`` until ``until`` on each trading day (instead of once
    a day). A failed run simply waits for the next interval."""
    until: time | None = None

    @property
    def repeating(self) -> bool:
        return self.every is not None


def _hhmm(text: str) -> time:
    h, m = text.split(":")
    return time(int(h), int(m))


def _require_session() -> None:
    from backtestlab.services.common import ServiceError
    from backtestlab.services.data import require_kite

    try:
        require_kite()
    except ServiceError as exc:
        raise NotReadyError(str(exc)) from exc


def _call(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    from backtestlab.services.common import ServiceError

    try:
        return fn()
    except ServiceError as exc:
        if exc.status == 409:  # token rejected / master missing: retry once fixed
            raise NotReadyError(str(exc)) from exc
        raise


def instruments_sync() -> dict[str, Any]:
    from backtestlab.services.data import run_instruments_sync

    _require_session()
    return _call(run_instruments_sync)


def candle_update() -> dict[str, Any]:
    """Top up every Kite series already stored, up to now (any timeframe)."""
    from backtestlab.services.data import FetchRequest, run_fetch

    _require_session()
    req = FetchRequest(update=True, timeframes=[])
    out = _call(lambda: run_fetch(req))
    if out.get("failed"):
        raise RuntimeError(out["message"])
    return out


def options_capture(cfg: ScheduleSettings) -> dict[str, Any]:
    """Today's candles for the live option chain of every tracked underlying."""
    from backtestlab.services.data import run_option_capture

    _require_session()
    summary: dict[str, Any] = {}
    errors: list[str] = []
    for underlying in cfg.options_underlyings:
        try:
            summary[underlying] = _call(
                lambda u=underlying: run_option_capture(  # type: ignore[misc]
                    u,
                    expiries=cfg.options_expiries,
                    interval=cfg.options_interval,
                    exchange=Exchange.NFO,
                )
            )
        except NotReadyError:
            raise
        except Exception as exc:  # one underlying failing must not hide the others
            errors.append(f"{underlying}: {exc}")
            continue
        if summary[underlying].get("failed"):
            errors.append(f"{underlying}: {summary[underlying]['failed']} task(s) failed")
    if errors:
        raise RuntimeError("; ".join(errors))
    return summary


# --------------------------------------------------------------------------- live trading


def _live_call(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """No Kite session yet is "not ready" (retried), not a failure."""
    from backtestlab.data.kite_auth import KiteAuthError, TokenExpiredError

    try:
        return fn()
    except (TokenExpiredError, KiteAuthError) as exc:
        raise NotReadyError(str(exc)) from exc


def live_login_reminder(settings: Settings) -> dict[str, Any]:
    """Send the one-tap Kite login link when today's session is missing."""
    from backtestlab.live.notify import build_notifier
    from backtestlab.services.data import kite_status

    st = kite_status()
    if st["logged_in"]:
        return {"logged_in": True}
    url = f"{settings.live.public_url.rstrip('/')}/kite/login"
    build_notifier(settings).send(
        f"Kite login needed for today's {settings.live.eval_time} ETF check "
        f"({settings.live.mode} mode). Tap to log in: {url}"
    )
    return {"logged_in": False, "reminded": True}


def live_cycle(settings: Settings) -> dict[str, Any]:
    from backtestlab.services.live import build_engine

    _require_live_session(settings)
    return _live_call(lambda: build_engine(settings).run_cycle())


def live_reconcile(settings: Settings) -> dict[str, Any]:
    from backtestlab.services.live import build_engine

    _require_session()
    return _live_call(lambda: build_engine(settings).reconcile())


def _require_live_session(settings: Settings) -> None:
    try:
        _require_session()
    except NotReadyError:
        from backtestlab.live.notify import build_notifier

        build_notifier(settings).send(
            f"ETF check skipped: not logged in to Kite. Log in: "
            f"{settings.live.public_url.rstrip('/')}/kite/login (it is retried)"
        )
        raise


def live_jobs(settings: Settings) -> list[JobSpec]:
    from backtestlab.core.market import SESSION_CLOSE, SESSION_OPEN

    cfg = settings.live
    jobs = [
        JobSpec(
            f"live_login_reminder_{t.replace(':', '')}",
            _hhmm(t),
            lambda: live_login_reminder(settings),
            "Send the Kite login link if today's session is missing",
        )
        for t in cfg.login_reminder_times
    ]
    jobs += [
        JobSpec(
            "live_cycle",
            _hhmm(cfg.eval_time),
            lambda: live_cycle(settings),
            f"{cfg.mode} trading: check {cfg.strategy} on the watchlist and place buys",
        ),
        JobSpec(
            "live_reconcile",
            SESSION_OPEN,
            lambda: live_reconcile(settings),
            "Sync order fills, place +target GTTs, close positions whose GTT triggered",
            every=timedelta(minutes=cfg.reconcile_minutes),
            until=time(SESSION_CLOSE.hour, SESSION_CLOSE.minute + 5),
        ),
    ]
    return jobs


JOBS = ("instruments_sync", "candle_update", "options_capture")


def build_jobs(settings: Settings) -> list[JobSpec]:
    cfg = settings.schedule
    jobs = [
        JobSpec(
            "instruments_sync",
            _hhmm(cfg.instruments_time),
            instruments_sync,
            "Sync the instrument master (NSE, BSE, NFO, BFO)",
        ),
        JobSpec(
            "candle_update",
            _hhmm(cfg.update_time),
            candle_update,
            "Incremental update of every stored Kite series",
        ),
    ]
    if cfg.options_underlyings:
        jobs.append(
            JobSpec(
                "options_capture",
                _hhmm(cfg.options_time),
                lambda: options_capture(cfg),
                f"Capture the live option chain candles of {', '.join(cfg.options_underlyings)}",
            )
        )
    if settings.live.enabled:
        jobs += live_jobs(settings)
    return sorted(jobs, key=lambda j: j.at)
