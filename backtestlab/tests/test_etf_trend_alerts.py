"""ETF Trend Plan alerts: selection, the Nifty filter, once-a-day dedupe, the final summary and
the scheduler wiring. Synthetic data, fake quotes: no Kite, no Telegram, no network."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from backtestlab.core.market import IST
from backtestlab.data.calendar import TradingCalendar
from backtestlab.live.broker import Quote
from backtestlab.live.notify import LogNotifier, MemoryNotifier
from backtestlab.live.signals import SignalResult
from backtestlab.scheduler import build_jobs
from backtestlab.scheduler import jobs as jobs_mod
from backtestlab.scheduler.jobs import NotReadyError
from backtestlab.services import etf_trend_alerts as mod
from backtestlab.services.common import ServiceError
from backtestlab.settings import ScheduleSettings, Settings

TODAY = date(2026, 12, 7)
NOW = datetime(2026, 12, 7, 11, 0, tzinfo=IST)
CLOSE = datetime(2026, 12, 7, 15, 40, tzinfo=IST)


def q(sym: str, ltp: float) -> Quote:
    return Quote(sym, ltp, ltp, ltp, ltp, ltp)


def settings(tmp_path: Path, **sched: Any) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path, schedule=ScheduleSettings(**sched))


class FakeCtx:
    """NIFTYBEES closes of 100 for ``closes`` sessions ending ``last`` (Fri 4 Dec, the session
    before TODAY)."""

    def __init__(self, closes: int = 60, last: str = "2026-12-04") -> None:
        idx = pd.date_range(end=last, periods=closes, freq="B", tz=IST)
        self.bars = pd.DataFrame({"close": [100.0] * closes}, index=idx)
        self.calendar = TradingCalendar([])
        self.store = SimpleNamespace(series_info=lambda key, tf: SimpleNamespace(instrument=key))
        self.loader = SimpleNamespace(load=lambda inst, tf: self.bars)


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> dict[str, set[str]]:
    """``fired`` is the set of ETFs whose rule fires; everything else is quiet."""
    state: dict[str, set[str]] = {"fired": set()}
    monkeypatch.setattr(mod, "get_ctx", FakeCtx)
    monkeypatch.setattr(mod, "load_strategy", lambda name, params: object())
    monkeypatch.setattr(
        mod,
        "list_etfs",
        lambda: [{"symbol": s} for s in ("GOLDBEES", "NIFTYBEES", "BANKBEES", "ITBEES")],
    )

    def fake_eval(
        strategy: object, symbols: list[str], exchange: str, quotes: dict[str, Quote], **kw: Any
    ) -> list[SignalResult]:
        return [
            SignalResult(s, s in state["fired"], quotes[s].last_price)
            if s in quotes
            else SignalResult(s, False, None, "no live quote (check the symbol)")
            for s in symbols
        ]

    monkeypatch.setattr(mod, "evaluate_signals", fake_eval)
    return state


def quotes_fn(nifty: float = 110.0) -> Any:
    def fn(symbols: list[str], exchange: str) -> dict[str, Quote]:
        return {s: q(s, nifty if s == "NIFTYBEES" else 50.0) for s in symbols}

    return fn


def test_selection_defaults_to_my_list_and_validates(tmp_path: Path, wired: Any) -> None:
    s = settings(tmp_path)
    assert "GOLDBEES" in mod.get_selection(s)
    assert mod.set_selection(["goldbees", " itbees ", "GOLDBEES"], s) == ["GOLDBEES", "ITBEES"]
    assert mod.get_selection(s) == ["GOLDBEES", "ITBEES"]
    with pytest.raises(ServiceError, match="NOPE"):
        mod.set_selection(["NOPE"], s)
    with pytest.raises(ServiceError):
        mod.set_selection([], s)


def test_trigger_is_messaged_once_per_day(tmp_path: Path, wired: Any) -> None:
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES", "ITBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    n = MemoryNotifier()
    out = mod.scan_today(s, quotes=quotes_fn(), notifier=n, now=NOW)
    assert out["new"] == ["GOLDBEES"]
    assert out["notified"]
    assert "GOLDBEES  50.00" in n.messages[0]
    assert "provisional" in n.messages[0]
    again = mod.scan_today(s, quotes=quotes_fn(), notifier=n, now=NOW + timedelta(minutes=15))
    assert again["new"] == []
    assert not again["notified"]
    assert len(n.messages) == 1
    wired["fired"] = {"GOLDBEES", "ITBEES"}  # a second ETF triggers later: only it is announced
    later = mod.scan_today(s, quotes=quotes_fn(), notifier=n, now=NOW + timedelta(hours=1))
    assert later["new"] == ["ITBEES"]
    assert "ITBEES" in n.messages[1]
    assert "GOLDBEES" not in n.messages[1]


def test_nifty_below_sma_blocks_everything(tmp_path: Path, wired: Any) -> None:
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    n = MemoryNotifier()
    out = mod.scan_today(s, quotes=quotes_fn(nifty=90.0), notifier=n, now=NOW)  # 90 < SMA 100
    assert not out["nifty_ok"]
    assert out["triggered"] == []
    assert n.messages == []
    assert "<=" in out["nifty_note"]


def test_nifty_filter_fails_closed_without_history(
    tmp_path: Path, wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "get_ctx", lambda: FakeCtx(closes=10))  # fewer than SMA 50
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    out = mod.scan_today(s, quotes=quotes_fn(), notifier=MemoryNotifier(), now=NOW)
    assert not out["nifty_ok"]
    assert out["triggered"] == []
    assert "need 50" in out["nifty_note"]


def test_nifty_filter_fails_closed_on_stale_history(
    tmp_path: Path, wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "get_ctx", lambda: FakeCtx(last="2026-11-27"))  # a week behind
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    out = mod.scan_today(s, quotes=quotes_fn(), notifier=MemoryNotifier(), now=NOW)
    assert not out["nifty_ok"]
    assert "stale" in out["nifty_note"]
    assert out["triggered"] == []


class FailingNotifier:
    def send(self, text: str) -> bool:
        return False


def test_failed_send_is_not_recorded_so_it_is_retried(tmp_path: Path, wired: Any) -> None:
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    out = mod.scan_today(s, quotes=quotes_fn(), notifier=FailingNotifier(), now=NOW)
    assert not out["notified"]
    n = MemoryNotifier()
    retry = mod.scan_today(s, quotes=quotes_fn(), notifier=n, now=NOW + timedelta(minutes=15))
    assert retry["new"] == ["GOLDBEES"]
    assert retry["notified"]


def test_missed_login_at_the_closing_scan_sends_a_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backtestlab.live import notify
    from backtestlab.services import data as data_svc

    n = MemoryNotifier()
    monkeypatch.setattr(notify, "build_notifier", lambda s: n)
    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": False, "message": "x"})
    cfg = Settings(_env_file=None)
    with pytest.raises(NotReadyError):
        jobs_mod.trend_alert_scan(cfg, final=False)
    assert n.messages == []  # intraday scans stay quiet (the reminders cover them)
    with pytest.raises(NotReadyError):
        jobs_mod.trend_alert_scan(cfg, final=True)
    assert "closing scan skipped" in n.messages[0]


def test_final_scan_always_sends_a_summary_and_reports_skips(tmp_path: Path, wired: Any) -> None:
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES", "ITBEES"], s)
    n = MemoryNotifier()

    def partial(symbols: list[str], exchange: str) -> dict[str, Quote]:
        return {k: v for k, v in quotes_fn()(symbols, exchange).items() if k != "ITBEES"}

    out = mod.scan_today(s, final=True, quotes=partial, notifier=n, now=CLOSE)
    assert out["notified"]
    assert "No ETF triggered (2 checked)" in n.messages[0]
    assert "Skipped 1: ITBEES" in n.messages[0]
    assert "no order was placed" in n.messages[0]
    assert "next open" in n.messages[0]


def test_log_only_notifier_is_not_counted_as_sent(tmp_path: Path, wired: Any) -> None:
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    out = mod.scan_today(s, quotes=quotes_fn(), notifier=LogNotifier(), now=NOW)
    assert out["new"] == ["GOLDBEES"]
    assert not out["notified"]
    # still new once Telegram is configured: it was never delivered
    n = MemoryNotifier()
    assert mod.scan_today(s, quotes=quotes_fn(), notifier=n, now=NOW)["notified"]


def test_notify_false_sends_nothing(tmp_path: Path, wired: Any) -> None:
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    n = MemoryNotifier()
    out = mod.scan_today(s, notify=False, quotes=quotes_fn(), notifier=n, now=NOW)
    assert out["triggered"]
    assert n.messages == []


# ------------------------------------------------------------------ scheduler wiring


def test_jobs_only_when_enabled() -> None:
    assert not any("trend" in j.name for j in build_jobs(Settings(_env_file=None)))
    on = Settings(_env_file=None, schedule=ScheduleSettings(trend_alerts=True))
    jobs = {j.name: j for j in build_jobs(on)}
    assert jobs["etf_trend_scan"].at == time(15, 0)  # the 3:00-3:15 window before the close
    assert jobs["etf_trend_scan"].every == timedelta(minutes=5)
    assert jobs["etf_trend_scan"].until == time(15, 10)
    assert jobs["etf_trend_final"].at == time(15, 15)
    assert not jobs["etf_trend_final"].repeating
    assert {"etf_trend_login_reminder_0845", "etf_trend_login_reminder_1430"} <= set(jobs)


def test_no_duplicate_reminders_when_live_trading_sends_its_own() -> None:
    from backtestlab.settings import LiveSettings

    both = Settings(
        _env_file=None,
        schedule=ScheduleSettings(trend_alerts=True),
        live=LiveSettings(enabled=True),
    )
    names = {j.name for j in build_jobs(both)}
    assert "etf_trend_scan" in names
    assert not any(n.startswith("etf_trend_login_reminder") for n in names)


def test_scan_job_is_not_ready_without_a_kite_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from backtestlab.services import data as data_svc

    monkeypatch.setattr(
        data_svc, "kite_status", lambda **kw: {"logged_in": False, "message": "Not logged in"}
    )
    with pytest.raises(NotReadyError):
        jobs_mod.trend_alert_scan(Settings(_env_file=None), final=False)


def test_login_reminder_sends_link_only_when_logged_out(monkeypatch: pytest.MonkeyPatch) -> None:
    from backtestlab.live import notify
    from backtestlab.services import data as data_svc

    n = MemoryNotifier()
    monkeypatch.setattr(notify, "build_notifier", lambda s: n)
    cfg = Settings(_env_file=None)
    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": True})
    assert jobs_mod.trend_login_reminder(cfg) == {"logged_in": True}
    assert n.messages == []
    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": False})
    assert jobs_mod.trend_login_reminder(cfg)["reminded"]
    assert n.messages[0].endswith("/kite/login")


# ------------------------------------------------------------------ API routes


def test_alert_selection_routes(
    tmp_path: Path, wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backtestlab.api.routes import etf_trend_plan as routes
    from backtestlab.services import data as data_svc
    from backtestlab.services.common import ServiceError

    cfg = settings(tmp_path, trend_alerts=True)
    monkeypatch.setattr(mod, "get_settings", lambda: cfg)
    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": True})
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    first = client.get("/etf-trend-plan/alerts").json()
    assert first["enabled"] is True
    assert first["kite_logged_in"] is True
    assert first["last_scan"] is None
    assert first["calendar_covers_year"] is False  # the fake calendar has no holiday list
    assert "GOLDBEES" in first["symbols"]
    saved = client.put("/etf-trend-plan/alerts", json={"symbols": ["itbees", "GOLDBEES"]})
    assert saved.json()["symbols"] == ["GOLDBEES", "ITBEES"]
    assert client.get("/etf-trend-plan/alerts").json()["symbols"] == ["GOLDBEES", "ITBEES"]
    assert client.put("/etf-trend-plan/alerts", json={"symbols": []}).status_code == 422
    with pytest.raises(ServiceError):  # unknown ETFs are refused (the real app maps this to 422)
        client.put("/etf-trend-plan/alerts", json={"symbols": ["NOPE"]})


def test_last_scan_is_kept_for_the_page_and_separate_from_the_selection(
    tmp_path: Path, wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backtestlab.services import data as data_svc

    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": True})
    s = settings(tmp_path, trend_alerts=True)
    mod.set_selection(["GOLDBEES", "ITBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    mod.scan_today(s, notify=False, quotes=quotes_fn(), notifier=MemoryNotifier(), now=NOW)
    mod.set_selection(
        ["ITBEES"], s
    )  # a selection saved after a scan keeps the scan, and vice versa
    page = mod.alert_selection(s)
    assert page.symbols == ["ITBEES"]
    assert page.last_scan is not None
    assert [h.symbol for h in page.last_scan.triggered] == ["GOLDBEES"]
    assert page.last_scan.checked == 2
    assert (tmp_path / "etf_trend_alerts_scan.json").exists()


def test_scan_now_needs_a_login_and_sends_nothing(
    tmp_path: Path, wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backtestlab.services import data as data_svc

    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": False, "message": "no"})
    with pytest.raises(ServiceError) as err:
        mod.scan_now()
    assert err.value.status == 409


def test_after_login_confirms_and_scans_only_in_market_hours(
    tmp_path: Path, wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backtestlab.live import notify

    s = settings(tmp_path, trend_alerts=True)
    n = MemoryNotifier()
    monkeypatch.setattr(notify, "build_notifier", lambda cfg: n)
    monkeypatch.setattr(mod, "build_notifier", lambda cfg: n)
    scans: list[datetime] = []
    monkeypatch.setattr(mod, "scan_today", lambda cfg, now=None, **kw: scans.append(now))
    mod.set_selection(["GOLDBEES"], s)
    mod.after_login(s, now=NOW)  # Monday 11:00 (FakeCtx's calendar has no holidays)
    assert "Kite login OK" in n.messages[0]
    assert scans == [NOW]
    mod.after_login(s, now=CLOSE)  # 15:40: the closing job takes over
    assert len(n.messages) == 2
    assert scans == [NOW]
    mod.after_login(settings(tmp_path), now=NOW)  # alerts switched off: silent
    assert len(n.messages) == 2


def test_after_login_never_raises(
    tmp_path: Path, wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(cfg: Any) -> Any:
        raise RuntimeError("telegram down")

    monkeypatch.setattr(mod, "build_notifier", boom)
    mod.after_login(settings(tmp_path, trend_alerts=True), now=NOW)


# ------------------------------------------------------------------ the login callback


def _callback_client(monkeypatch: pytest.MonkeyPatch, login: Any) -> tuple[Any, list[int]]:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backtestlab.api.routes import data as routes_data
    from backtestlab.services import data as data_svc

    calls: list[int] = []
    monkeypatch.setattr(data_svc, "kite_complete_login", login)
    monkeypatch.setattr(routes_data, "after_login", lambda: calls.append(1))
    app = FastAPI()
    app.include_router(routes_data.router)
    return TestClient(app, raise_server_exceptions=False), calls


def test_callback_runs_the_follow_up_once_after_a_good_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, calls = _callback_client(monkeypatch, lambda *a, **kw: {"user_id": "AB1234"})
    resp = client.get("/kite/callback?request_token=t&status=success&state=s")
    assert resp.status_code == 200
    assert "Logged in to Kite" in resp.text
    assert calls == [1]


def test_callback_with_a_bad_state_triggers_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*a: Any, **kw: Any) -> dict[str, Any]:
        raise ServiceError("Login callback state mismatch; ignoring it", 400)

    client, calls = _callback_client(monkeypatch, refuse)
    client.get("/kite/callback?request_token=t&status=success&state=forged")
    client.get("/kite/callback?status=success")  # no token at all
    assert calls == []


def test_a_failing_follow_up_still_logs_you_in(
    tmp_path: Path, wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real after_login, with Telegram down, must leave the callback page at 200."""
    from backtestlab.api.routes import data as routes_data

    def boom(cfg: Any) -> Any:
        raise RuntimeError("telegram down")

    monkeypatch.setattr(mod, "build_notifier", boom)
    monkeypatch.setattr(mod, "get_settings", lambda: settings(tmp_path, trend_alerts=True))
    client, _ = _callback_client(monkeypatch, lambda *a, **kw: {"user_id": "AB1234"})
    monkeypatch.setattr(routes_data, "after_login", mod.after_login)
    assert client.get("/kite/callback?request_token=t&status=success&state=s").status_code == 200


# ------------------------------------------------------------------ state files


def test_an_old_single_file_layout_is_still_read(tmp_path: Path, wired: Any) -> None:
    import json

    s = settings(tmp_path, trend_alerts=True)
    (tmp_path / "etf_trend_alerts.json").write_text(
        json.dumps({"symbols": ["ITBEES"], "sent": {"2026-12-07": ["ITBEES"]}, "last_scan": {}})
    )
    assert mod.get_selection(s) == ["ITBEES"]
    out = mod.scan_today(s, quotes=quotes_fn(), notifier=MemoryNotifier(), now=NOW)
    assert out["checked"] == 1  # the old file's "sent" is ignored, nothing crashes


def test_scans_do_not_overwrite_each_others_alerted_list(tmp_path: Path, wired: Any) -> None:
    """A second scan (as the post-login one would be) reads the first's 'already alerted' list."""
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    first, second = MemoryNotifier(), MemoryNotifier()
    mod.scan_today(s, quotes=quotes_fn(), notifier=first, now=NOW)
    mod.scan_today(s, quotes=quotes_fn(), notifier=second, now=NOW)
    assert len(first.messages) == 1
    assert second.messages == []
    assert (tmp_path / "etf_trend_alerts_scan.lock").exists()  # scans run under a file lock
    assert not list(tmp_path.glob("*.tmp"))  # and leave no temp files behind


def test_two_scans_at_the_same_moment_announce_an_etf_once(tmp_path: Path, wired: Any) -> None:
    import threading
    import time as _time

    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}

    class Slow(MemoryNotifier):
        def send(self, text: str) -> None:
            _time.sleep(0.2)  # a slow Telegram call: the other scan must wait, then see the list
            super().send(text)

    shared = Slow()
    threads = [
        threading.Thread(
            target=lambda: mod.scan_today(s, quotes=quotes_fn(), notifier=shared, now=NOW)
        )
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(shared.messages) == 1


def test_summary_before_the_close_is_labelled_provisional(tmp_path: Path, wired: Any) -> None:
    s = settings(tmp_path)
    mod.set_selection(["GOLDBEES"], s)
    wired["fired"] = {"GOLDBEES"}
    n = MemoryNotifier()
    at_1515 = datetime(2026, 12, 7, 15, 15, tzinfo=IST)
    mod.scan_today(s, final=True, quotes=quotes_fn(), notifier=n, now=at_1515)
    assert "provisional" in n.messages[0]
    assert "confirmed" not in n.messages[0]
    assert "GOLDBEES" in n.messages[0]


def test_identical_skip_reasons_are_grouped_into_one_line() -> None:
    stale = "daily history is stale (last bar 2026-12-07, expected 2026-12-16)"
    errors = [SignalResult(f"ETF{i}", False, 1.0, stale) for i in range(34)]
    errors.append(SignalResult("ITBEES", False, None, "no live quote"))
    text = mod.format_message(
        when=NOW,
        final=False,
        triggered=[],
        new=[],
        nifty_ok=True,
        nifty_note="ok",
        checked=35,
        errors=errors,
    )
    assert text.count("stale") == 1
    assert "Skipped 35: 34 ETFs (daily history is stale" in text
    assert "ITBEES (no live quote)" in text
    assert "ETF7" not in text
    assert len(text) < 400


# ------------------------------------------------------------------ login page opens by itself


def _reminder(monkeypatch: pytest.MonkeyPatch, **cfg: Any) -> tuple[MemoryNotifier, dict[str, Any]]:
    from backtestlab.live import notify
    from backtestlab.services import data as data_svc
    from backtestlab.settings import LiveSettings

    n = MemoryNotifier()
    monkeypatch.setattr(notify, "build_notifier", lambda s: n)
    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": False})
    public = cfg.pop("public_url", "http://localhost:8000")
    st = Settings(
        _env_file=None,
        live=LiveSettings(public_url=public),
        schedule=ScheduleSettings(**cfg),
    )
    return n, jobs_mod.trend_login_reminder(st)


def test_reminder_opens_the_login_page_on_this_mac(
    monkeypatch: pytest.MonkeyPatch, browser_opened: list[str]
) -> None:
    n, out = _reminder(monkeypatch)
    assert browser_opened == ["http://localhost:8000/kite/login"]
    assert out["opened_browser"] is True
    assert "opened on your Mac" in n.messages[0]
    assert n.messages[0].endswith("http://localhost:8000/kite/login")


def test_reminder_does_not_open_a_page_for_a_phone_link_or_when_switched_off(
    monkeypatch: pytest.MonkeyPatch, browser_opened: list[str]
) -> None:
    n, out = _reminder(monkeypatch, public_url="https://mini.tailnet.ts.net")
    assert browser_opened == []
    assert out["opened_browser"] is False
    assert "Tap to log in" in n.messages[0]
    _reminder(monkeypatch, trend_open_browser=False)
    assert browser_opened == []


def test_a_browser_that_fails_to_open_never_breaks_the_reminder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import webbrowser

    def boom(url: str, *a: Any, **kw: Any) -> bool:
        raise RuntimeError("no display")

    monkeypatch.setattr(webbrowser, "open", boom)
    n, out = _reminder(monkeypatch)
    assert out["opened_browser"] is False
    assert "Tap to log in" in n.messages[0]
