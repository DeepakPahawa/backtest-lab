"""Pre-trade risk checks. Every buy passes through :func:`check_order`, which returns the first
reason to refuse it (or ``None``). Pure function over an explicit snapshot, so each rule is
tested on its own and nothing can be skipped by a code path that forgets a check."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from backtestlab.core.market import in_session
from backtestlab.data.calendar import TradingCalendar


@dataclass(frozen=True)
class RiskSnapshot:
    now: datetime
    calendar: TradingCalendar
    mode: str
    enabled: bool
    armed: bool
    kill_switch: bool
    held: frozenset[str] = field(default_factory=frozenset)
    """Symbols with an open position or a buy still working."""
    ordered_today: frozenset[str] = field(default_factory=frozenset)
    orders_today: int = 0
    max_orders_per_day: int = 3
    spent_today: float = 0.0
    max_daily_value: float = 0.0
    max_order_value: float = 0.0


def check_order(snap: RiskSnapshot, *, symbol: str, qty: int, price: float) -> str | None:
    value = qty * price
    checks: list[tuple[bool, str]] = [
        (snap.kill_switch, "kill switch is on"),
        (not snap.enabled, "live trading is disabled (LIVE__ENABLED=false)"),
        (snap.mode == "live" and not snap.armed, "live mode is not armed (backtestlab live arm)"),
        (not snap.calendar.is_trading_day(snap.now.date()), "not a trading day"),
        (not in_session(snap.now), "market is closed"),
        (symbol in snap.held, f"{symbol} is already held or has a working buy"),
        (symbol in snap.ordered_today, f"{symbol} was already ordered today"),
        (snap.orders_today >= snap.max_orders_per_day, "daily order limit reached"),
        (qty < 1, "not enough cash for one unit within the limits"),
        (value > snap.max_order_value + 1e-6, "order value above LIVE__MAX_ORDER_VALUE"),
        (
            snap.spent_today + value > snap.max_daily_value + 1e-6,
            "daily value limit (LIVE__MAX_DAILY_VALUE) reached",
        ),
    ]
    return next((reason for failed, reason in checks if failed), None)
