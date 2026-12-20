"""Trend-plan options: strategy choice and start / end year apply to every trend-plan page."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.services.common import ServiceError
from backtestlab.services.etf_trend_plan import TrendPlanRequest
from backtestlab.services.stock_trend_plan import StockTrendPlanRequest
from backtestlab.services.trend_options import (
    DEFAULT_STRATEGY,
    STOCK_DEFAULT_STRATEGY,
    build_strategy,
    eligible_strategies,
    window,
)


@pytest.mark.parametrize("cls", [TrendPlanRequest, StockTrendPlanRequest])
def test_every_trend_plan_request_has_strategy_and_years(cls: type) -> None:
    req = cls(strategy="etf_trend", start_year=2023, end_year=2025)
    assert (req.strategy, req.start_year, req.end_year) == ("etf_trend", 2023, 2025)
    assert cls().strategy == (
        STOCK_DEFAULT_STRATEGY if cls is StockTrendPlanRequest else DEFAULT_STRATEGY
    )
    assert cls().start_year is None  # optional: blank means all stored data


def test_years_become_first_and_last_day() -> None:
    req = TrendPlanRequest(start_year=2023, end_year=2025)
    assert window(req) == (date(2023, 1, 1), date(2025, 12, 31))
    assert window(TrendPlanRequest()) == (None, None)


def test_exact_dates_win_over_years() -> None:
    req = TrendPlanRequest(start_year=2023, start=date(2024, 3, 1))
    assert window(req)[0] == date(2024, 3, 1)


def test_end_before_start_rejected() -> None:
    with pytest.raises(ValidationError):
        TrendPlanRequest(start_year=2025, end_year=2023)


def test_eligible_strategies_lists_daily_entry_long_rules() -> None:
    names = {s["name"] for s in eligible_strategies()}
    assert {DEFAULT_STRATEGY, "etf_trend"} <= names


def test_build_strategy_params_and_errors() -> None:
    assert build_strategy(DEFAULT_STRATEGY, {"rsi_min": 55}) is not None
    with pytest.raises(ServiceError):
        build_strategy("no_such_strategy", {})


def test_blank_target_falls_back_to_the_strategys_own_target_pct() -> None:
    from backtestlab.services.etf_trend_plan import TrendPlanRequest
    from backtestlab.services.trend_options import resolve_target

    assert resolve_target(TrendPlanRequest(target_pct=3)) == 3  # the page's choice wins
    assert resolve_target(TrendPlanRequest()) == 5  # etf_income's default target_pct
    own = TrendPlanRequest(strategy_params={"target_pct": 2.5})
    assert resolve_target(own) == 2.5  # the strategy's param
    assert resolve_target(TrendPlanRequest(strategy="etf_trend")) == 5  # no target param


# --------------------------------------------------------------------------- entry filters


@pytest.mark.parametrize("cls", [TrendPlanRequest, StockTrendPlanRequest])
def test_requests_take_entry_filters(cls: type) -> None:
    req = cls(entry_filters=["rsi_bull_div", "no_rsi_bear_div"], filter_within=5)
    assert (req.entry_filters, req.filter_within) == (["rsi_bull_div", "no_rsi_bear_div"], 5)
    assert cls().entry_filters == []  # default: no filter, the run is unchanged
    with pytest.raises(ValidationError, match="unknown entry filter"):
        cls(entry_filters=["no_such_filter"])


def test_filter_only_removes_buy_signals_and_leaves_the_class_alone() -> None:
    from backtestlab.core.interfaces import FrameSet
    from backtestlab.core.timeframe import Timeframe
    from backtestlab.sdk.rules import COLUMNS
    from backtestlab.sdk.testing import synthetic_frames
    from backtestlab.services import trend_filters

    bars = synthetic_frames(Timeframe.D1, (), cycle_bars=60, cycle_amp=0.08)[Timeframe.D1]
    col = COLUMNS["entry_long"]

    def entries(filters: list[str]) -> pd.Series:
        s = build_strategy("any_instrument_trend", {}, filters, 15)
        return s.prepare_frames(FrameSet(Timeframe.D1, {Timeframe.D1: bars}))[col].astype(bool)

    plain = entries([])
    for name in trend_filters.FILTERS:
        filtered = entries([name])
        assert not (filtered & ~plain).any(), name  # a filter never adds a buy
    assert entries(["no_rsi_bear_div"]).sum() > 0
    assert entries([]).equals(plain)  # the class rules were not changed by earlier builds
    assert {f["name"] for f in trend_filters.describe()} == set(trend_filters.FILTERS)


def test_rsi_above_needs_a_level_and_keys_the_cache() -> None:
    from backtestlab.services.etf_trend_plan import TrendPlanRequest
    from backtestlab.services.trend_options import filters_key, parse_filters_key

    with pytest.raises(ValueError, match="needs a level"):
        TrendPlanRequest(entry_filters=["rsi_above"])
    a = TrendPlanRequest(entry_filters=["rsi_above"], rsi_above=50)
    b = TrendPlanRequest(entry_filters=["rsi_above"], rsi_above=60)
    assert filters_key(a) != filters_key(b)
    assert parse_filters_key(filters_key(a))[2] == 50
    # the level is irrelevant (and does not split the cache) when the filter is not ticked
    off = TrendPlanRequest(entry_filters=["volume_surge"], rsi_above=50)
    assert parse_filters_key(filters_key(off))[2] is None


def test_a_run_saved_with_the_old_rsi_range_filter_still_loads() -> None:
    from backtestlab.services.etf_trend_plan import TrendPlanRequest

    req = TrendPlanRequest.model_validate(
        {"entry_filters": ["volume_surge", "rsi_range"], "rsi_min": 50, "rsi_max": 80}
    )
    assert req.entry_filters == ["volume_surge", "rsi_above"]
    assert req.rsi_above == 50
