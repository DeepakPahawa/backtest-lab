"""Kite session status, historical fetch / update jobs, stored-series status and quality."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from backtestlab.core.enums import Exchange
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.kite_fetcher import BulkFetcher, FetchTask, build_tasks
from backtestlab.data.quality import check_series
from backtestlab.data.timeutil import as_ist, now_ist
from backtestlab.services.backtests import parse_timeframes
from backtestlab.services.common import NotFoundError, ServiceError, clean, get_ctx, records
from backtestlab.services.universes import UniverseSelector, resolve_symbols

Progress = Callable[[int, int, str], None]

DEFAULT_LOOKBACK: dict[Timeframe, timedelta] = {
    Timeframe.D1: timedelta(days=5 * 365),
    Timeframe.H1: timedelta(days=2 * 365),
}
FALLBACK_LOOKBACK = timedelta(days=60)

_login_state: dict[str, str] = {}
"""The ``state`` of the login URL last handed out (checked when the callback arrives)."""


class FetchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    universe: UniverseSelector | None = Field(
        default=None, description="Symbols to fetch; omit with update=true to refresh everything."
    )
    timeframes: list[str] = Field(default_factory=lambda: ["1D"], examples=[["1H", "1D"]])
    start: date | None = Field(default=None, description="Default: 5y of 1D, 2y of 1H.")
    end: date | None = None
    force: bool = Field(default=False, description="Refetch the range even if stored.")
    update: bool = Field(
        default=False, description="Incrementally top up the series already stored, up to now."
    )
    resume: str | None = Field(default=None, description="Resume an earlier fetch job id.")


# --------------------------------------------------------------------------- Kite session


def kite_status(*, check: bool = False) -> dict[str, Any]:
    """Whether a valid daily Kite session is cached (``check``: also ask Kite)."""
    from backtestlab.data.kite_auth import KiteAuth, KiteAuthError
    from backtestlab.settings import get_settings

    settings = get_settings()
    out: dict[str, Any] = {
        "configured": bool(settings.kite_api_key),
        "logged_in": False,
        "status": "not_configured",
        "user_id": None,
        "login_at": None,
        "expires_at": None,
        "message": "",
    }
    if not settings.kite_api_key:
        out["message"] = "Set KITE_API_KEY and KITE_API_SECRET in .env"
        return out
    try:
        auth = KiteAuth.from_settings(settings)
    except KiteAuthError as exc:
        out["message"] = str(exc)
        return out
    cached = auth.cache.load()
    if cached is None:
        out |= {"status": "logged_out", "message": "Not logged in to Kite."}
        return out
    expired = cached.is_expired(now_ist())
    out |= {
        "status": "expired" if expired else "valid",
        "logged_in": not expired,
        "user_id": cached.user_id,
        "login_at": cached.login_at.isoformat(),
        "expires_at": cached.expires_at.isoformat(),
        "message": "Session expired; log in again." if expired else "",
    }
    if check and not expired:
        from kiteconnect import exceptions as kex

        try:
            auth.client().profile()
        except kex.TokenException:
            out |= {"status": "rejected", "logged_in": False, "message": "Kite rejected the token."}
    return out


def kite_login_url() -> dict[str, str]:
    from backtestlab.data.kite_auth import KiteAuth, KiteAuthError, new_state
    from backtestlab.settings import get_settings

    try:
        auth = KiteAuth.from_settings(get_settings())
        state = new_state()
        url = auth.login_url(state)
    except KiteAuthError as exc:
        raise ServiceError(str(exc), 409) from exc
    _login_state["state"] = state
    return {"url": url, "state": state}


def kite_complete_login(token_or_url: str, *, require_state: bool = False) -> dict[str, Any]:
    """Finish the login with a request token or the whole redirect URL. ``require_state``
    (browser callbacks): when a login URL was handed out, the redirect must carry its state."""
    from backtestlab.data.kite_auth import KiteAuth, KiteAuthError, parse_request_token
    from backtestlab.settings import get_settings

    try:
        token = parse_request_token(
            token_or_url, expected_state=_login_state.get("state"), require_state=require_state
        )
        KiteAuth.from_settings(get_settings()).complete_login(token)
    except KiteAuthError as exc:
        raise ServiceError(str(exc), 400) from exc
    except ValueError as exc:
        raise ServiceError(str(exc), 400) from exc
    _login_state.clear()
    return kite_status()


def kite_logout() -> dict[str, Any]:
    from backtestlab.data.kite_auth import KiteAuth, KiteAuthError
    from backtestlab.settings import get_settings

    with contextlib.suppress(KiteAuthError):
        KiteAuth.from_settings(get_settings()).logout()
    return kite_status()


def require_kite() -> None:
    """Refuse early (409) when a fetch could not authenticate."""
    st = kite_status()
    if not st["logged_in"]:
        raise ServiceError(st["message"] or "Not logged in to Kite. Log in on the Data page.", 409)


# --------------------------------------------------------------------------- fetch jobs


def _tasks_for_fetch(ctx: Any, req: FetchRequest) -> tuple[list[FetchTask], str]:
    sel = req.universe
    if sel is None:
        raise ServiceError("Give a universe (symbols, industry, index...) to fetch")
    symbols = resolve_symbols(ctx, sel)
    if not symbols:
        raise ServiceError("The selected universe has no symbols", 422)
    found, missing = ctx.master.get_many(sel.exchange, list(dict.fromkeys(symbols)))
    if not found:
        raise ServiceError(
            f"None of the symbols are in the {sel.exchange.value} instrument master; "
            "sync instruments first.",
            409,
        )
    bases = list(dict.fromkeys(tf.base for tf in parse_timeframes(req.timeframes)))
    end = as_ist(req.end) if req.end else now_ist()
    tasks: list[FetchTask] = []
    for base in bases:
        start = (
            as_ist(req.start) if req.start else end - DEFAULT_LOOKBACK.get(base, FALLBACK_LOOKBACK)
        )
        tasks += build_tasks(ctx.store, found, base, start, end, force=req.force)
    desc = f"api fetch {','.join(b.value for b in bases)} x{len(found)}"
    if missing:
        desc += f" ({len(missing)} not in master)"
    return tasks, desc


def _tasks_for_update(ctx: Any, req: FetchRequest) -> tuple[list[FetchTask], str]:
    wanted = {s.upper() for s in resolve_symbols(ctx, req.universe)} if req.universe else set()
    bases = {tf.base for tf in parse_timeframes(req.timeframes)} if req.timeframes else set()
    end = now_ist()
    tasks: list[FetchTask] = []
    for info in ctx.store.list_series(source="kite"):
        inst = info.instrument
        if bases and info.timeframe not in bases:
            continue
        if wanted and inst.tradingsymbol not in wanted and (inst.underlying or "") not in wanted:
            continue
        if info.last_ts is None:
            continue
        if info.continuous:
            contract = ctx.master.nearest_future(inst.underlying or "", inst.exchange)
            tasks += build_tasks(
                ctx.store, [contract], info.timeframe, info.last_ts, end, continuous=True
            )
        else:
            # Kite serves no candles for expired contracts: topping them up can only fail.
            if inst.expiry is not None and inst.expiry < end.date():
                continue
            tasks += build_tasks(ctx.store, [inst], info.timeframe, info.last_ts, end)
    return tasks, f"api update x{len(tasks)}"


def run_fetch(req: FetchRequest, progress: Progress | None = None) -> dict[str, Any]:
    """Fetch (or top up) candles from Kite. Resumable: the bulk job id is in the result."""
    from backtestlab.data.kite_auth import KiteAuthError, TokenExpiredError
    from backtestlab.data.kite_fetcher import FetchError

    ctx = get_ctx()
    try:
        if req.resume:
            job_id = req.resume
        else:
            tasks, desc = (_tasks_for_update if req.update else _tasks_for_fetch)(ctx, req)
            if not tasks:
                return {
                    "job_id": None,
                    "tasks": 0,
                    "done": 0,
                    "failed": 0,
                    "rows": 0,
                    "errors": [],
                    "message": "Nothing to fetch: everything is already stored.",
                }
            job_id = ctx.bulk.create_job(tasks, desc)

        def on_task(n: int, total: int, task: FetchTask, rows: int) -> None:
            if progress:
                progress(
                    n, total, f"{task.target.tradingsymbol} {task.timeframe.value}: {rows} bars"
                )

        result = ctx.bulk.run(job_id, progress=on_task)
    except (TokenExpiredError, KiteAuthError, FetchError) as exc:
        raise ServiceError(str(exc), 409) from exc
    return {
        "job_id": job_id,
        "tasks": result.done + result.failed,
        "done": result.done,
        "failed": result.failed,
        "rows": result.rows,
        "errors": [str(e) for e in result.errors[:20]],
        "message": "ok" if result.ok else f"{result.failed} task(s) failed; resume job {job_id}",
    }


def run_instruments_sync(exchanges: list[str] | None = None) -> dict[str, Any]:
    from backtestlab.data.instruments import DEFAULT_EXCHANGES
    from backtestlab.data.kite_auth import KiteAuthError, TokenExpiredError

    ctx = get_ctx()
    try:
        chosen = [Exchange(e.upper()) for e in exchanges] if exchanges else list(DEFAULT_EXCHANGES)
    except ValueError as exc:
        raise ServiceError(str(exc), 422) from exc
    try:
        counts = ctx.master.sync(ctx.kite, chosen)
    except (TokenExpiredError, KiteAuthError) as exc:
        raise ServiceError(str(exc), 409) from exc
    return {"synced": {ex.value: n for ex, n in counts.items()}}


def option_contracts(
    master: Any,
    underlying: str,
    *,
    expiries: int = 1,
    exchange: Exchange = Exchange.NFO,
    min_strike: float | None = None,
    max_strike: float | None = None,
    today: date | None = None,
) -> tuple[list[Any], list[date]]:
    """Live option contracts on ``underlying`` for its ``expiries`` nearest expiries (with
    the optional strike band) and those expiry dates."""
    from backtestlab.core.enums import Segment

    options = master.list(exchange, segment=Segment.OPTIONS, underlying=underlying.upper())
    day = today or now_ist().date()
    live = sorted({o.expiry for o in options if o.expiry and o.expiry >= day})[:expiries]
    chosen = [
        o
        for o in options
        if o.expiry in live
        and o.strike is not None
        and (min_strike is None or o.strike >= min_strike)
        and (max_strike is None or o.strike <= max_strike)
    ]
    return chosen, live


def run_option_capture(
    underlying: str,
    *,
    expiries: int = 1,
    interval: str = "minute",
    exchange: Exchange = Exchange.NFO,
    start: date | None = None,
) -> dict[str, Any]:
    """Store today's candles for the live option chain of ``underlying``.

    Kite has no history for expired options, so this must run every trading day after the
    close; it is what builds the options history backtests rely on.
    """
    from backtestlab.data.kite_auth import KiteAuthError, TokenExpiredError
    from backtestlab.data.kite_fetcher import FetchError

    ctx = get_ctx()
    chosen, live = option_contracts(ctx.master, underlying, expiries=expiries, exchange=exchange)
    if not chosen:
        raise ServiceError(
            f"No live {exchange.value} options on {underlying}. Sync the instrument master first.",
            409,
        )
    tf = parse_timeframes([interval])[0].base
    begin = as_ist(start or now_ist().date())
    try:
        tasks = build_tasks(ctx.store, chosen, tf, begin, now_ist())
        if not tasks:
            return {"underlying": underlying, "contracts": len(chosen), "rows": 0, "done": 0}
        job_id = ctx.bulk.create_job(tasks, f"capture-options {underlying} {tf.value}")
        result = ctx.bulk.run(job_id)
    except (TokenExpiredError, KiteAuthError, FetchError) as exc:
        raise ServiceError(str(exc), 409) from exc
    return {
        "underlying": underlying,
        "contracts": len(chosen),
        "expiries": [d.isoformat() for d in live],
        "job_id": job_id,
        "done": result.done,
        "failed": result.failed,
        "rows": result.rows,
        "errors": [str(e) for e in result.errors[:10]],
    }


# --------------------------------------------------------------------------- status / quality


def data_status() -> dict[str, Any]:
    ctx = get_ctx()
    series = [
        {
            "key": s.key,
            "exchange": s.instrument.exchange.value,
            "symbol": s.instrument.tradingsymbol,
            "segment": s.instrument.segment.value,
            "timeframe": s.timeframe.value,
            "source": s.source,
            "rows": s.rows,
            "first": s.first_ts,
            "last": s.last_ts,
            "updated_at": s.updated_at,
        }
        for s in ctx.store.list_series()
    ]
    masters = {}
    for ex in Exchange:
        synced = ctx.master.latest_as_of(ex)
        if synced:
            masters[ex.value] = synced
    return clean(
        {
            "kite": kite_status(),
            "instrument_master": masters,
            "series": series,
            "series_count": len(series),
            "fetch_jobs": BulkFetcher(None, ctx.store, ctx.db).jobs(15),  # type: ignore[arg-type]
        }
    )


def quality_report(
    symbols: list[str] | None, timeframe: str | None, exchange: Exchange = Exchange.NSE
) -> dict[str, Any]:
    """Run the data-quality checks over stored series (optionally one symbol / timeframe)."""
    ctx = get_ctx()
    tf_filter = Timeframe.parse(timeframe).base if timeframe else None
    wanted = {s.upper() for s in symbols or []}
    issues: list[dict[str, Any]] = []
    checked = 0
    for info in ctx.store.list_series():
        if info.instrument.exchange is not exchange and wanted:
            continue
        if wanted and info.instrument.tradingsymbol not in wanted:
            continue
        if tf_filter and info.timeframe is not tf_filter:
            continue
        df = ctx.store.read(info.instrument, info.timeframe)
        checked += 1
        for i in check_series(df, info.instrument, info.timeframe, ctx.calendar):
            issues.append(
                {
                    "key": i.key,
                    "timeframe": i.timeframe.value,
                    "check": i.check,
                    "severity": i.severity,
                    "count": i.count,
                    "sample": list(i.sample),
                }
            )
    return {
        "series_checked": checked,
        "errors": sum(1 for i in issues if i["severity"] == "error"),
        "warnings": sum(1 for i in issues if i["severity"] == "warning"),
        "issues": issues,
    }


def load_bars(  # noqa: PLR0917
    symbol: str,
    timeframe: str,
    exchange: Exchange = Exchange.NSE,
    start: date | None = None,
    end: date | None = None,
    limit: int | None = 5000,
) -> pd.DataFrame:
    """Stored OHLCV bars (any backtest timeframe) for charting."""
    ctx = get_ctx()
    tf = parse_timeframes([timeframe])[0]
    key = f"{exchange.value}:{symbol.upper()}"
    info = ctx.store.series_info(key, tf.base)
    if info is None:
        raise NotFoundError(f"No stored {tf.base.value} data for {key}")
    bars = ctx.loader.load(
        info.instrument,
        tf,
        datetime.combine(start, datetime.min.time()) if start else None,
        datetime.combine(end, datetime.min.time()) if end else None,
    )
    out: pd.DataFrame = bars.tail(limit) if limit else bars
    return out


def bars_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    cols = [c for c in ("open", "high", "low", "close", "volume") if c in df.columns]
    out = df[cols].copy()
    out.insert(0, "time", [t.isoformat() for t in df.index])
    return records(out)
