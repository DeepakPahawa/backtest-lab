"""Position sizing and price rounding for live orders (pure functions)."""

from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULT_TICK = 0.01
"""NSE ETFs trade in 1-paisa ticks."""


def _ticks(price: float, tick: float) -> float:
    return price / tick


def round_down(price: float, tick: float = DEFAULT_TICK) -> float:
    return round(math.floor(_ticks(price, tick) + 1e-9) * tick, 4)


def round_up(price: float, tick: float = DEFAULT_TICK) -> float:
    return round(math.ceil(_ticks(price, tick) - 1e-9) * tick, 4)


def limit_price(ltp: float, buffer_bps: float, tick: float = DEFAULT_TICK) -> float:
    """A marketable buy limit: LTP plus the buffer, rounded down to the tick (never below LTP)."""
    return max(round_up(ltp, tick), round_down(ltp * (1 + buffer_bps / 10_000), tick))


def target_price(entry: float, target_pct: float, tick: float = DEFAULT_TICK) -> float:
    """The GTT trigger: ``entry x (1 + target%)`` rounded *up*, so the target is never short."""
    return round_up(entry * (1 + target_pct / 100), tick)


@dataclass(frozen=True)
class Size:
    qty: int
    budget: float
    """Rupees this order may use (the tightest of the limits below)."""
    limited_by: str
    """``alloc_pct`` / ``max_order_value`` / ``max_daily_value``."""


def size_order(
    *,
    cash_left: float,
    price: float,
    max_alloc_pct: float,
    max_order_value: float,
    daily_value_left: float,
) -> Size:
    """Whole units affordable within ``max_alloc_pct`` of the cash still free in this cycle and
    the rupee caps. ``qty`` is 0 when not even one unit fits."""
    caps = {
        "alloc_pct": max(0.0, cash_left) * max_alloc_pct / 100,
        "max_order_value": max_order_value,
        "max_daily_value": max(0.0, daily_value_left),
    }
    limited_by = min(caps, key=lambda k: caps[k])
    budget = caps[limited_by]
    qty = math.floor(budget / price + 1e-9) if price > 0 else 0
    return Size(qty=max(0, qty), budget=budget, limited_by=limited_by)
