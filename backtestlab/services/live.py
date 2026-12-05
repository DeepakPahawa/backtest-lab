"""Live trading operations shared by the API, the CLI and the scheduler."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from backtestlab.core.enums import Exchange
from backtestlab.data.timeutil import now_ist
from backtestlab.live.broker import Broker, KiteBroker, PaperBroker
from backtestlab.live.engine import LiveEngine
from backtestlab.live.notify import Notifier, build_notifier
from backtestlab.live.signals import StrategyNotLiveableError
from backtestlab.live.store import LiveStore
from backtestlab.services.common import ServiceError, get_ctx
from backtestlab.settings import Settings, get_settings

SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&_.\-]{0,29}$")
MAX_WATCHLIST = 25
CONFIRM = "LIVE"


def build_broker(settings: Settings, store: LiveStore) -> Broker:
    kite = KiteBroker.from_settings(settings)
    if settings.live.mode == "live":
        return kite
    return PaperBroker(store, kite.quotes, starting_cash=settings.live.paper_cash)


def top_up_history(symbols: list[str], exchange: str) -> dict[str, Any]:
    """Fetch any missing daily candles of the watchlist (up to now) before evaluating."""
    from backtestlab.services.data import FetchRequest, run_fetch
    from backtestlab.services.universes import UniverseSelector

    req = FetchRequest(
        universe=UniverseSelector(symbols=symbols, exchange=Exchange(exchange)),
        timeframes=["1D"],
    )
    return run_fetch(req)


def build_engine(
    settings: Settings | None = None,
    *,
    notifier: Notifier | None = None,
    broker: Broker | None = None,
) -> LiveEngine:
    settings = settings or get_settings()
    cfg = settings.live
    store = LiveStore.open(settings.results_url)
    return LiveEngine(
        cfg,
        store=store,
        broker=broker or build_broker(settings, store),
        notifier=notifier or build_notifier(settings),
        data_ctx=get_ctx(),
        top_up=lambda symbols: top_up_history(symbols, cfg.exchange),
    )


def _guard(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Map expected errors onto API status codes."""
    from backtestlab.data.kite_auth import KiteAuthError, TokenExpiredError

    try:
        return fn(*args, **kwargs)
    except StrategyNotLiveableError as exc:
        raise ServiceError(str(exc), 422) from exc
    except (TokenExpiredError, KiteAuthError) as exc:
        raise ServiceError(f"{exc} (log in to Kite first)", 409) from exc


# --------------------------------------------------------------------------- operations


def live_status() -> dict[str, Any]:
    from backtestlab.services.data import kite_status

    engine = build_engine()
    out = engine.status()
    out["kite"] = kite_status()
    if engine.mode == "paper" and isinstance(engine.broker, PaperBroker):
        out["paper_cash"] = engine.broker.available_cash()
    return out


def run_now(*, dry_run: bool = True, confirm: str | None = None) -> dict[str, Any]:
    engine = build_engine()
    if not dry_run and engine.mode == "live" and confirm != CONFIRM:
        raise ServiceError(f'Placing real orders needs confirm="{CONFIRM}"', 400)
    out: dict[str, Any] = _guard(engine.run_cycle, dry_run=dry_run)
    return out


def reconcile() -> dict[str, Any]:
    out: dict[str, Any] = _guard(build_engine().reconcile)
    return out


def set_kill_switch(on: bool, reason: str = "") -> dict[str, Any]:
    engine = build_engine()
    engine.set_kill_switch(on, reason)
    return engine.status()


def set_armed(on: bool, confirm: str | None = None) -> dict[str, Any]:
    engine = build_engine()
    if on and confirm != CONFIRM:
        raise ServiceError(f'Arming needs confirm="{CONFIRM}"', 400)
    if on and not engine.cfg.enabled:
        raise ServiceError("Set LIVE__ENABLED=true before arming", 409)
    engine.set_armed(on)
    return engine.status()


def set_watchlist(symbols: list[str]) -> dict[str, Any]:
    clean = list(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))
    if not clean:
        raise ServiceError("Give at least one symbol", 422)
    if len(clean) > MAX_WATCHLIST:
        raise ServiceError(f"At most {MAX_WATCHLIST} symbols", 422)
    bad = [s for s in clean if not SYMBOL.match(s)]
    if bad:
        raise ServiceError(f"Invalid symbol(s): {', '.join(bad)}", 422)
    engine = build_engine()
    exchange = Exchange(engine.cfg.exchange)
    db = engine.ctx.db
    synced = db.conn.execute(
        "SELECT COUNT(*) FROM instruments WHERE exchange = ?", (exchange.value,)
    ).fetchone()[0]
    if synced:
        _, missing = engine.ctx.master.get_many(exchange, clean)
        if missing:
            raise ServiceError(
                f"Not in the {exchange.value} instrument master: {', '.join(missing)}", 422
            )
    engine.set_watchlist(clean)
    return engine.status()


def list_orders(limit: int = 200) -> list[dict[str, Any]]:
    return build_engine().store.orders(limit)


def list_positions(limit: int = 200) -> list[dict[str, Any]]:
    return build_engine().store.positions(limit)


def list_signals(days: int = 30) -> list[dict[str, Any]]:
    since = now_ist().date() - timedelta(days=days)
    return build_engine().store.signals(since=since)


def list_audit(limit: int = 100) -> list[dict[str, Any]]:
    return build_engine().store.recent_audit(limit)
