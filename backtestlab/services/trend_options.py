"""Shared options of the trend-plan pages (ETF, stock and every future one).

Rules every trend-plan page follows (see ``.claude/rules/strategy-pages.md``):

* **Strategy**: any saved daily rule strategy with an ``entry_long`` condition (YAML or Python
  rule strategy in the registry) can drive the page, with its own parameters. The strategy gives
  the *signal* only; the page's fund rules (slots, target sell, Nifty filter, charges) stay.
* **Period**: ``start_year`` / ``end_year`` (or exact ``start`` / ``end`` dates) choose which
  sessions are simulated. Indicators are still computed on the full stored history, so a 2023
  start has warmed-up indicators and no lookahead is introduced. Blank means all stored data.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from pydantic import BaseModel, Field, model_validator

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.rules import RuleStrategy
from backtestlab.services import trend_exit_choice, trend_filters
from backtestlab.services.common import ServiceError
from backtestlab.services.trend_exit_choice import StopMode

DEFAULT_STRATEGY = "etf_income"
STOCK_DEFAULT_STRATEGY = "stock_trend_income"
D1 = Timeframe.D1


class StrategyChoice(BaseModel):
    """Strategy and period fields shared by every trend-plan request."""

    strategy: str = Field(default=DEFAULT_STRATEGY, description="Saved daily rule strategy")
    strategy_params: dict[str, Any] = Field(
        default_factory=dict, description="Overrides of the strategy's parameters"
    )
    start_year: int | None = Field(default=None, ge=1990, le=2100, description="First year")
    end_year: int | None = Field(default=None, ge=1990, le=2100, description="Last year")
    start: date | None = None
    end: date | None = None
    entry_filters: list[str] = Field(
        default_factory=list,
        description="Entry filters ANDed into the strategy's buy signal (services/trend_filters)",
    )
    filter_within: int = Field(
        default=trend_filters.DEFAULT_WITHIN, ge=0, le=60, description="Filter look-back in bars"
    )

    rsi_above: float | None = Field(
        default=None, ge=0, le=100, description="RSI(14) level of the rsi_above filter"
    )

    exit_rules: list[str] = Field(
        default_factory=list,
        description="Exit signals, sold when ANY fires (OR): named rules, ema_cross_down:F:S, "
        "strategy (its own exit), or none alone. Empty keeps the page's own exits "
        "(services/trend_exit_choice)",
    )
    stop_mode: StopMode = Field(default="default", description="Stop-loss kind")
    stop_value: float | None = Field(
        default=None, gt=0, le=90, description="Stop %, or N candles for low_n"
    )
    time_exit_bars: int | None = Field(
        default=None, ge=1, le=1000, description="Sell after this many sessions"
    )
    use_target: bool = Field(default=True, description="Keep the page's profit target")
    exit_target_pct: float | None = Field(
        default=None,
        gt=0,
        le=1000,
        description="Profit target in % above the buy price; replaces the page's own target",
    )

    @model_validator(mode="before")
    @classmethod
    def _legacy_rsi_range(cls, data: Any) -> Any:
        """Runs and presets saved with the old ``rsi_range`` filter keep working: its minimum
        is the new ``rsi_above`` level, and its ``rsi_min`` / ``rsi_max`` fields are dropped."""
        if not isinstance(data, dict):
            return data
        filters = data.get("entry_filters") or []
        old = bool({"rsi_min", "rsi_max"} & data.keys()) or "rsi_range" in filters
        if not old:
            return data
        data = dict(data)
        lo = data.pop("rsi_min", None)
        data.pop("rsi_max", None)
        names = ["rsi_above" if n == "rsi_range" else n for n in data.get("entry_filters") or []]
        data["entry_filters"] = names
        if data.get("rsi_above") is None:
            data["rsi_above"] = lo
        return data

    @model_validator(mode="after")
    def _known_exit(self) -> StrategyChoice:
        if bad := trend_exit_choice.unknown_rules(self.exit_rules):
            raise ValueError(f"unknown exit rule(s): {', '.join(bad)}")
        if self.stop_mode in ("pct", "trail_pct", "low_n") and self.stop_value is None:
            raise ValueError("stop_value is required for this stop-loss")
        if self.stop_mode == "low_n" and (
            int(self.stop_value or 0) != self.stop_value or not 2 <= int(self.stop_value or 0) <= 60
        ):
            raise ValueError("low_n needs a whole number of candles from 2 to 60")
        return self

    @model_validator(mode="after")
    def _years_in_order(self) -> StrategyChoice:
        if self.start_year and self.end_year and self.end_year < self.start_year:
            raise ValueError("end_year is before start_year")
        return self

    @model_validator(mode="after")
    def _known_filters(self) -> StrategyChoice:
        if bad := trend_filters.unknown(self.entry_filters):
            raise ValueError(f"unknown entry filter(s): {', '.join(bad)}")
        if "rsi_above" in self.entry_filters and self.rsi_above is None:
            raise ValueError("the RSI above filter needs a level")
        return self


def params_key(params: dict[str, Any]) -> str:
    """Hashable form of the strategy parameters (cache key of the panels)."""
    return json.dumps(params, sort_keys=True, default=str)


def filters_key(req: StrategyChoice) -> str:
    """Hashable form of the entry filters (the other half of the panel cache key)."""
    if not req.entry_filters:
        return ""
    data: dict[str, Any] = {"filters": sorted(req.entry_filters), "within": req.filter_within}
    if "rsi_above" in req.entry_filters:  # only then does the level matter (and key the cache)
        data["rsi_above"] = req.rsi_above
    return json.dumps(data)


def parse_filters_key(key: str) -> tuple[list[str], int, float | None]:
    if not key:
        return [], trend_filters.DEFAULT_WITHIN, None
    data = json.loads(key)
    return list(data["filters"]), int(data["within"]), data.get("rsi_above")


def window(req: StrategyChoice) -> tuple[date | None, date | None]:
    """First and last day to simulate: exact dates win over years."""
    start = req.start or (date(req.start_year, 1, 1) if req.start_year else None)
    end = req.end or (date(req.end_year, 12, 31) if req.end_year else None)
    return start, end


DEFAULT_TARGET_PCT = 5.0


def resolve_target(req: Any) -> float:
    """The +target % to simulate: the one the page passed, else the strategy's own ``target_pct``
    param (set in ``strategy_params`` or its default), else :data:`DEFAULT_TARGET_PCT`."""
    if req.target_pct is not None:
        return float(req.target_pct)
    own = getattr(build_strategy(req.strategy, req.strategy_params).params, "target_pct", None)
    return float(own) if own else DEFAULT_TARGET_PCT


def build_strategy(  # noqa: PLR0917
    name: str,
    params: dict[str, Any],
    filters: list[str] | None = None,
    within: int = trend_filters.DEFAULT_WITHIN,
    rsi_above: float | None = None,
    exit_rule: str = "",
) -> RuleStrategy:
    """Instantiate the chosen strategy; it must be a daily rule strategy with ``entry_long``.

    ``filters`` (names from :mod:`trend_filters`) are ANDed into its ``entry_long``."""
    try:
        strategy = registry.strategies.create(name, dict(params))
    except registry.UnknownPluginError as exc:
        raise ServiceError(str(exc), 404) from exc
    except ValueError as exc:  # pydantic validation of the params
        raise ServiceError(f"Bad parameters for {name}: {exc}", 422) from exc
    if not isinstance(strategy, RuleStrategy) or "entry_long" not in strategy.conditions:
        raise ServiceError(f"{name} has no entry_long rule, so it gives no buy signal", 422)
    if strategy.primary_timeframe() not in (None, D1):
        raise ServiceError(f"{name} is not a daily (D1) strategy", 422)
    strategy = trend_filters.apply(strategy, list(filters or []), within, rsi_above)
    return trend_exit_choice.apply_rule(strategy, exit_rule)


def eligible_strategies() -> list[dict[str, Any]]:
    """Saved strategies a trend-plan page can use: daily rule strategies with ``entry_long``."""
    out = []
    for name in registry.strategies.names():
        try:
            build_strategy(name, {})
            desc = registry.strategies.describe(name).to_dict()
        except Exception:
            continue
        out.append({"name": name, "summary": desc.get("summary", "")})
    return out


def data_years(ctx: Any, keys: list[str]) -> dict[str, int | None]:
    """First and last calendar year of the stored daily bars of ``keys`` (NSE:SYMBOL)."""
    firsts, lasts = [], []
    for key in keys:
        info = ctx.store.series_info(key, D1.base)
        if info is not None and info.first_ts is not None and info.last_ts is not None:
            firsts.append(info.first_ts.year)
            lasts.append(info.last_ts.year)
    return {
        "first_year": min(firsts) if firsts else None,
        "last_year": max(lasts) if lasts else None,
    }


def options(ctx: Any, keys: list[str], default: str = DEFAULT_STRATEGY) -> dict[str, Any]:
    """Payload of ``GET /<page>/options``: strategies the page can use and the data years."""
    return {
        "default_strategy": default,
        "strategies": eligible_strategies(),
        "entry_filters": trend_filters.describe(),
        **trend_exit_choice.describe(),
        **data_years(ctx, keys),
    }
