"""``alerts doctor``: the checklist is read-only and a broken check never becomes a traceback."""

from __future__ import annotations

import subprocess
import sys
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
import requests
from pydantic import SecretStr
from typer.testing import CliRunner

from backtestlab.cli.alert_cmds import alerts_app
from backtestlab.core.market import IST
from backtestlab.data.calendar import TradingCalendar
from backtestlab.data.timeutil import now_ist
from backtestlab.live.signals import previous_session
from backtestlab.services import data as data_svc
from backtestlab.services import etf_trend_doctor as doc
from backtestlab.settings import LiveSettings, ScheduleSettings, Settings


def settings(*, telegram: bool = True, alerts: bool = True, token: bool = True) -> Settings:
    live = LiveSettings(
        telegram_bot_token=SecretStr("1:x") if telegram else None,
        telegram_chat_id="42" if telegram else None,
        public_url="http://localhost:8000",
    )
    return Settings(
        _env_file=None,
        live=live,
        schedule=ScheduleSettings(trend_alerts=alerts),
        api_token=SecretStr("t" * 32) if token else None,
    )


def wire(monkeypatch: pytest.MonkeyPatch, *, current: bool = True, api: bool = True) -> None:
    cal = TradingCalendar([now_ist().date().replace(month=1, day=26)])
    last = previous_session(cal, now_ist().date())
    if not current:
        last = last - timedelta(days=10)
    idx = pd.DatetimeIndex([pd.Timestamp(last, tz=IST)])
    ctx = SimpleNamespace(
        calendar=cal,
        store=SimpleNamespace(series_info=lambda key, tf: SimpleNamespace(instrument=key)),
        loader=SimpleNamespace(load=lambda inst, tf: pd.DataFrame({"close": [1.0]}, index=idx)),
    )
    monkeypatch.setattr(doc, "get_ctx", lambda: ctx)
    monkeypatch.setattr(
        data_svc, "kite_status", lambda **kw: {"logged_in": True, "expires_at": "tomorrow 06:00"}
    )
    monkeypatch.setattr(
        requests,
        "get",
        lambda url, timeout=0, allow_redirects=True: SimpleNamespace(
            status_code=200 if api else 503
        ),
    )
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0 if api else 1)
    )


def by_name(checks: list[doc.Check]) -> dict[str, doc.Check]:
    return {c.name: c for c in checks}


def test_everything_in_place_has_no_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    wire(monkeypatch)
    monkeypatch.setattr(sys, "platform", "darwin")
    checks = by_name(doc.doctor(settings()))
    assert {c.status for c in checks.values()} == {"OK"}
    assert "http://localhost:8000/kite/callback" in checks["Login link"].detail


def test_each_problem_says_what_to_do(monkeypatch: pytest.MonkeyPatch) -> None:
    wire(monkeypatch, current=False, api=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    checks = by_name(doc.doctor(settings(telegram=False, alerts=False, token=False)))
    assert checks["Alert job"].status == "FAIL"
    assert "SCHEDULE__TREND_ALERTS" in checks["Alert job"].detail
    assert checks["Telegram"].status == "FAIL"
    assert checks["API"].status == "FAIL"
    assert "install.sh" in checks["API"].detail
    assert checks["Always-on agents"].status == "FAIL"
    assert checks["API token"].status == "WARN"
    assert checks["Daily data"].status == "WARN"


def test_a_check_that_crashes_becomes_a_fail_line(monkeypatch: pytest.MonkeyPatch) -> None:
    wire(monkeypatch)

    def boom() -> Any:
        raise RuntimeError("store locked")

    monkeypatch.setattr(doc, "get_ctx", boom)
    checks = by_name(doc.doctor(settings()))
    assert checks["Holiday list"].status == "FAIL"
    assert "could not check (RuntimeError)" in checks["Holiday list"].detail
    assert checks["Telegram"].status == "OK"  # the others still ran


def test_the_command_exits_non_zero_only_when_something_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backtestlab.cli import alert_cmds

    monkeypatch.setattr(alert_cmds, "get_settings", settings)
    ok = [doc.Check("A", "OK", "fine"), doc.Check("B", "WARN", "look")]
    monkeypatch.setattr(doc, "doctor", lambda s: ok)
    res = CliRunner().invoke(alerts_app, ["doctor"])
    assert res.exit_code == 0
    assert "Ready" in res.output
    monkeypatch.setattr(doc, "doctor", lambda s: [*ok, doc.Check("C", "FAIL", "broken")])
    res = CliRunner().invoke(alerts_app, ["doctor"])
    assert res.exit_code == 1
    assert "1 to fix" in res.output
