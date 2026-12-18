"""ETF Trend Plan alerts: which of your ETFs trigger the strategy today, sent to Telegram.

Rules of the alert:

* **Same entry rule** as the ETF Trend Plan simulation: EMA 9 crosses above EMA 26 and RSI(14) is
  above ``rsi_min`` on the daily bar, and the Nifty (NIFTYBEES) is above its ``nifty_sma``-day SMA.
* **Today's bar is still forming.** It is built from the live Kite quote (open / high / low / LTP
  as the close) on top of stored daily history that must be complete up to the previous session
  (``live/signals.py``); a stale series is reported, never guessed. A signal seen during the
  session is *provisional*; the **final** scan after the close confirms it, and the order would
  fill at the *next* session's open (the simulation's rule - nothing is bought at today's price).
* **Alert once per ETF per day**: intraday scans only message ETFs that newly triggered since the
  last alert; the final scan always sends the full summary, even when nothing triggered.
* **Read-only**: quotes only. This module never places, modifies or cancels an order.
* The selection (the ETFs you watch) lives in ``DATA_DIR/etf_trend_alerts.json`` (written by the
  app); the per-day "already alerted" list and the last scan live in
  ``DATA_DIR/etf_trend_alerts_scan.json`` (written by scans), so neither writer can overwrite the
  other. With no selection it is your own ETF list (``MY_ETFS``).
* Every scan re-reads the selection, so a change in the app applies from the next scan.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from backtestlab.core.timeframe import Timeframe
from backtestlab.data.timeutil import now_ist
from backtestlab.live.broker import KiteBroker, Quote
from backtestlab.live.notify import LogNotifier, Notifier, build_notifier
from backtestlab.live.signals import (
    SignalResult,
    StrategyNotLiveableError,
    evaluate_signals,
    load_strategy,
    previous_session,
)
from backtestlab.log import get_logger
from backtestlab.services.common import ServiceError, get_ctx
from backtestlab.services.etf_topn import BENCHMARK
from backtestlab.services.etf_trend_plan import MY_ETFS, STRATEGY, list_etfs
from backtestlab.settings import Settings, get_settings

log = get_logger(__name__)
D1 = Timeframe.D1
EXCHANGE = "NSE"
MAX_NAMED = 5  # ETFs named in a "skipped" line before it just counts them
QuoteFn = Callable[[list[str], str], dict[str, Quote]]


def _state_path(settings: Settings) -> Path:
    return settings.data_dir / "etf_trend_alerts.json"


def _scan_path(settings: Settings) -> Path:
    return settings.data_dir / "etf_trend_alerts_scan.json"


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(path: Path, data: dict[str, Any]) -> None:
    """Atomic write; a unique temp file, so two writers never trip over each other's."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2, sort_keys=True))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """One scan at a time across processes (the scheduler's and the API's post-login scan), so
    the same ETF is never announced twice and the 'already alerted' list is never overwritten."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def get_selection(settings: Settings | None = None) -> list[str]:
    """The ETFs being watched: the saved selection, else your own ETF list."""
    settings = settings or get_settings()
    saved = _load(_state_path(settings)).get("symbols")
    if isinstance(saved, list) and saved:
        return [str(s) for s in saved]
    return sorted(MY_ETFS)


def set_selection(symbols: list[str], settings: Settings | None = None) -> list[str]:
    """Save the ETFs to watch (each must be in the ETF universe)."""
    settings = settings or get_settings()
    chosen = sorted({s.strip().upper() for s in symbols if s.strip()})
    if not chosen:
        raise ServiceError("Select at least one ETF", 422)
    unknown = sorted(set(chosen) - {e["symbol"] for e in list_etfs()})
    if unknown:
        raise ServiceError(f"Not in the ETF universe: {', '.join(unknown)}", 422)
    path = _state_path(settings)
    data = _load(path)
    data["symbols"] = chosen
    _save(path, data)
    return chosen


class ScanHit(BaseModel):
    symbol: str
    price: float | None


class ScanError(BaseModel):
    symbol: str
    error: str | None


class ScanSummary(BaseModel):
    """One scan of the selected ETFs (the last one is kept for the Watch alerts page)."""

    at: str
    date: str
    final: bool
    checked: int
    nifty_ok: bool
    nifty_note: str
    triggered: list[ScanHit]
    errors: list[ScanError]
    notified: bool


class AlertSelection(BaseModel):
    """The ETFs the daily alerts watch, and the state of the alert machinery."""

    symbols: list[str]
    enabled: bool = Field(description="Is the alert job switched on (SCHEDULE__TREND_ALERTS)?")
    kite_logged_in: bool
    calendar_covers_year: bool = Field(
        description="False when the NSE holiday list has no entry for this year: the scheduler "
        "would then treat holidays as trading days."
    )
    last_scan: ScanSummary | None = None


class AlertSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbols: list[str] = Field(min_length=1)


def _summary(out: dict[str, Any], at: datetime) -> ScanSummary:
    return ScanSummary(
        at=at.isoformat(),
        date=out["date"],
        final=out["final"],
        checked=out["checked"],
        nifty_ok=out["nifty_ok"],
        nifty_note=out["nifty_note"],
        triggered=[ScanHit(**h) for h in out["triggered"]],
        errors=[ScanError(**e) for e in out["errors"]],
        notified=out["notified"],
    )


def alert_selection(settings: Settings | None = None) -> AlertSelection:
    from backtestlab.services.data import kite_status

    settings = settings or get_settings()
    last = _load(_scan_path(settings)).get("last_scan")
    try:
        summary = ScanSummary(**last) if isinstance(last, dict) else None
    except ValueError:
        summary = None
    return AlertSelection(
        symbols=get_selection(settings),
        enabled=settings.schedule.trend_alerts,
        kite_logged_in=bool(kite_status()["logged_in"]),
        calendar_covers_year=get_ctx().calendar.covers(now_ist().date()),
        last_scan=summary,
    )


def save_alert_selection(req: AlertSelectionRequest) -> AlertSelection:
    settings = get_settings()
    set_selection(req.symbols, settings)
    return alert_selection(settings)


def scan_now() -> ScanSummary:
    """Scan now for the Watch alerts page: needs today's login, sends nothing."""
    from backtestlab.services.data import require_kite

    require_kite()
    now = now_ist()
    return _summary(scan_today(get_settings(), notify=False, now=now), now)


def after_login(settings: Settings | None = None, *, now: datetime | None = None) -> None:
    """Right after the Kite login link is used: confirm on Telegram and, inside market hours on a
    trading day, scan at once instead of waiting for the next interval. Never raises."""
    try:
        settings = settings or get_settings()
        if not settings.schedule.trend_alerts:
            return
        now = now or now_ist()
        picked = len(get_selection(settings))
        build_notifier(settings).send(f"Kite login OK. Watching {picked} ETFs for the signal.")
        in_hours = time(9, 15) <= now.time() <= time(15, 35)
        if in_hours and get_ctx().calendar.is_trading_day(now.date()):
            scan_today(settings, now=now)
    except Exception as exc:  # a login must never fail because of the follow-up
        log.warning("etf_trend_after_login_failed", error=type(exc).__name__)


def _nifty_filter(ctx: Any, quote: Quote | None, today: date, length: int) -> tuple[bool, str]:
    """Nifty (NIFTYBEES) above its ``length``-day SMA, today's LTP counted as today's close.
    Anything that cannot be worked out blocks the signal (the filter fails closed)."""
    if quote is None:
        return False, f"no live quote for {BENCHMARK}"
    info = ctx.store.series_info(f"{EXCHANGE}:{BENCHMARK}", D1)
    if info is None:
        return False, f"no stored daily history for {BENCHMARK}"
    bars = ctx.loader.load(info.instrument, D1)
    history = bars[pd.DatetimeIndex(bars.index).date < today]
    expected = previous_session(ctx.calendar, today)
    if history.empty or history.index[-1].date() < expected:
        return False, f"{BENCHMARK} daily history is stale (expected a bar for {expected})"
    closes = history["close"].astype(float).tolist()
    closes.append(quote.last_price)
    if len(closes) < length:
        return False, f"only {len(closes)} {BENCHMARK} closes, need {length}"
    sma = sum(closes[-length:]) / length
    ok = quote.last_price > sma
    return ok, f"{BENCHMARK} {quote.last_price:.2f} {'>' if ok else '<='} SMA{length} {sma:.2f}"


def format_message(
    *,
    when: datetime,
    final: bool,
    triggered: list[SignalResult],
    new: list[SignalResult],
    nifty_ok: bool,
    nifty_note: str,
    checked: int,
    errors: list[SignalResult],
) -> str:
    stamp = f"{when:%a %d %b %H:%M} IST"
    if final and when.time() < time(15, 30):
        head = f"ETF Trend Plan - summary {stamp} (provisional: the close can still change it)"
        shown = triggered
    elif final:
        head = f"ETF Trend Plan - close {stamp} (confirmed; a buy would fill at the next open)"
        shown = triggered
    else:
        head = f"ETF Trend Plan - {stamp} (provisional until the close)"
        shown = new
    lines = [head, f"Nifty filter: {'OK' if nifty_ok else 'BLOCKED'} ({nifty_note})"]
    if shown:
        lines.append(f"Triggered ({len(shown)} of {checked} ETFs):")
        lines += [f"  {r.symbol}  {r.price:.2f}" for r in shown if r.price is not None]
    elif final:
        lines.append(f"No ETF triggered ({checked} checked).")
    if errors:
        # One line per reason, not per ETF: 34 identical "stale" errors would be unreadable.
        by_reason: dict[str, list[str]] = {}
        for r in errors:
            by_reason.setdefault(r.error or "unknown reason", []).append(r.symbol)
        groups = [
            f"{', '.join(syms) if len(syms) <= MAX_NAMED else f'{len(syms)} ETFs'} ({reason})"
            for reason, syms in by_reason.items()
        ]
        lines.append(f"Skipped {len(errors)}: " + "; ".join(groups))
    lines.append("Information only - no order was placed.")
    return "\n".join(lines)


def scan_today(
    settings: Settings | None = None,
    *,
    final: bool = False,
    notify: bool = True,
    quotes: QuoteFn | None = None,
    notifier: Notifier | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Check the selected ETFs against today's forming bar and (optionally) message the result."""
    settings = settings or get_settings()
    cfg = settings.schedule
    now = now or now_ist()
    today = now.date()
    symbols = get_selection(settings)
    try:
        strategy = load_strategy(STRATEGY, {"rsi_min": cfg.trend_rsi_min})
    except StrategyNotLiveableError as exc:
        raise ServiceError(str(exc), 422) from exc
    quote_fn = quotes or KiteBroker.from_settings(settings).quotes
    live = quote_fn(sorted(set(symbols) | {BENCHMARK}), EXCHANGE)
    ctx = get_ctx()
    nifty_ok, nifty_note = _nifty_filter(ctx, live.get(BENCHMARK), today, cfg.trend_nifty_sma)
    results = evaluate_signals(strategy, symbols, EXCHANGE, live, ctx=ctx, today=today)
    errors = [r for r in results if r.error]
    triggered = [r for r in results if r.fired and not r.error] if nifty_ok else []

    path = _scan_path(settings)
    with _locked(path):
        state = _load(path)
        sent: dict[str, list[str]] = state.get("sent", {})
        already = set(sent.get(today.isoformat(), []))
        new = [r for r in triggered if r.symbol not in already]
        message = format_message(
            when=now,
            final=final,
            triggered=triggered,
            new=new,
            nifty_ok=nifty_ok,
            nifty_note=nifty_note,
            checked=len(symbols),
            errors=errors,
        )
        notifier = notifier or build_notifier(settings)
        delivered = False
        if notify and (final or new):
            ok = notifier.send(message)
            delivered = ok is not False and not isinstance(notifier, LogNotifier)
            if delivered:  # a failed send is not recorded, so the next scan announces it again
                state["sent"] = {today.isoformat(): sorted(already | {r.symbol for r in triggered})}
                try:
                    _save(path, state)
                except OSError as exc:  # the message went out: do not fail (and resend) the job
                    log.warning("etf_trend_alert_state_unsaved", error=type(exc).__name__)
        result: dict[str, Any] = {
            "date": today.isoformat(),
            "final": final,
            "checked": len(symbols),
            "nifty_ok": nifty_ok,
            "nifty_note": nifty_note,
            "triggered": [{"symbol": r.symbol, "price": r.price} for r in triggered],
            "new": [r.symbol for r in new],
            "errors": [{"symbol": r.symbol, "error": r.error} for r in errors],
            "notified": delivered,
            "message": message,
        }
        state["last_scan"] = _summary(result, now).model_dump()
        try:
            _save(path, state)
        except OSError as exc:
            log.warning("etf_trend_alert_state_unsaved", error=type(exc).__name__)
    return result
