"""A checklist for the ETF Trend Plan alerts: is everything in place for tomorrow's scan?

Rules: read-only and quiet. Nothing is sent to Telegram and nothing is asked of Kite; it only
reads settings, the saved login (status, never the token), the local data store and the local
API's ``/health``. Each check says OK, WARN (works, but look) or FAIL (alerts will not work),
with the one thing to do about it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from backtestlab.core.timeframe import Timeframe
from backtestlab.data.timeutil import now_ist
from backtestlab.live.signals import previous_session
from backtestlab.services.common import get_ctx
from backtestlab.services.etf_topn import BENCHMARK
from backtestlab.settings import Settings

Status = Literal["OK", "WARN", "FAIL"]
AGENTS = ("com.backtestlab.api", "com.backtestlab.scheduler")


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str


def _local(url: str) -> bool:
    from backtestlab.scheduler.jobs import is_local_url

    return is_local_url(url)


def _telegram(settings: Settings) -> Check:
    live = settings.live
    if live.telegram_bot_token and live.telegram_chat_id:
        return Check("Telegram", "OK", "bot token and chat id are set (`alerts telegram-test`)")
    return Check("Telegram", "FAIL", "set LIVE__TELEGRAM_BOT_TOKEN and LIVE__TELEGRAM_CHAT_ID")


def _enabled(settings: Settings) -> Check:
    if settings.schedule.trend_alerts:
        return Check("Alert job", "OK", "SCHEDULE__TREND_ALERTS is on")
    return Check("Alert job", "FAIL", "set SCHEDULE__TREND_ALERTS=true, then restart")


def _login_link(settings: Settings) -> Check:
    base = settings.live.public_url.rstrip("/")
    where = (
        "opens on this Mac when you are reminded"
        if _local(base) and settings.schedule.trend_open_browser
        else "sent in the message"
    )
    return Check(
        "Login link",
        "OK",
        f"{base}/kite/login ({where}); Kite redirect URL must be {base}/kite/callback",
    )


def _api(settings: Settings) -> Check:
    import requests

    base = settings.live.public_url.rstrip("/")
    if not _local(base):
        return Check("API", "WARN", f"{base} is not a local address: not probed from here")
    try:
        ok = requests.get(f"{base}/health", timeout=3, allow_redirects=False).status_code == 200
    except Exception:
        ok = False
    if ok:
        return Check("API", "OK", f"answers at {base}")
    return Check("API", "FAIL", f"nothing answers at {base}: run deploy/macos/install.sh")


def _api_token(settings: Settings) -> Check:
    if settings.api_token:
        return Check("API token", "OK", "API_TOKEN is set")
    return Check(
        "API token", "WARN", "API_TOKEN is empty: the API is open to anything that reaches it"
    )


def _kite(settings: Settings) -> Check:
    from backtestlab.services.data import kite_status

    st = kite_status()
    if st["logged_in"]:
        return Check("Kite login", "OK", f"logged in, valid until {st['expires_at']}")
    return Check(
        "Kite login", "WARN", "not logged in today: the next reminder opens the login page"
    )


def _calendar() -> Check:
    year = now_ist().year
    if get_ctx().calendar.covers(now_ist().date()):
        return Check("Holiday list", "OK", f"has {year}")
    return Check(
        "Holiday list", "FAIL", f"no {year} entries in nse_holidays.yaml: holidays would run"
    )


def _data() -> Check:
    import pandas as pd

    ctx = get_ctx()
    today = now_ist().date()
    info = ctx.store.series_info(f"NSE:{BENCHMARK}", Timeframe.D1)
    if info is None:
        return Check("Daily data", "FAIL", f"no stored {BENCHMARK} candles: run a data fetch")
    bars = ctx.loader.load(info.instrument, Timeframe.D1)
    done = bars[pd.DatetimeIndex(bars.index).date < today]
    last = done.index[-1].date() if len(done) else None
    expected = previous_session(ctx.calendar, today)
    if last is not None and last >= expected:
        return Check("Daily data", "OK", f"{BENCHMARK} is current (last bar {last})")
    return Check(
        "Daily data",
        "WARN",
        f"{BENCHMARK} ends {last}, expected {expected}: the 16:05 update fixes it",
    )


def _agents() -> Check:
    if sys.platform != "darwin":
        return Check("Always-on agents", "WARN", "launchd checks are macOS only")
    missing = [
        label
        for label in AGENTS
        if subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, check=False
        ).returncode
        != 0
    ]
    if not missing:
        return Check("Always-on agents", "OK", "API and scheduler are running under launchd")
    return Check(
        "Always-on agents",
        "FAIL",
        f"not running: {', '.join(missing)}: run deploy/macos/install.sh",
    )


def doctor(settings: Settings) -> list[Check]:
    """Every check; one that crashes becomes a FAIL line, never a traceback."""
    steps: list[tuple[str, Callable[[], Check]]] = [
        ("Alert job", lambda: _enabled(settings)),
        ("Telegram", lambda: _telegram(settings)),
        ("Login link", lambda: _login_link(settings)),
        ("API", lambda: _api(settings)),
        ("API token", lambda: _api_token(settings)),
        ("Always-on agents", _agents),
        ("Kite login", lambda: _kite(settings)),
        ("Holiday list", _calendar),
        ("Daily data", _data),
    ]
    out: list[Check] = []
    for name, step in steps:
        try:
            out.append(step())
        except Exception as exc:
            out.append(Check(name, "FAIL", f"could not check ({type(exc).__name__})"))
    return out
