"""EMA Cross + Volume page: the crosses table matches the strategy, no lookahead, validation."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core import registry
from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.rules import COLUMNS
from backtestlab.sdk.testing import synthetic_frames
from backtestlab.services.ema_vp_cross import STRATEGY, EmaVpCrossRequest, evaluate

D1 = Timeframe.D1
LOOSE = {"min_turnover": 0, "min_price": 0, "os_level": 100, "setup_bars": 20}


@pytest.fixture(scope="module")
def bars() -> pd.DataFrame:
    return synthetic_frames(D1, (), cycle_bars=60, cycle_amp=0.08)[D1]


def params(over: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = registry.strategies.create(STRATEGY, over).params.model_dump()
    return out


@pytest.mark.parametrize(
    "over",
    [
        {},
        LOOSE,
        {**LOOSE, "use_div": 0},
        {**LOOSE, "use_div": 0, "vol_mult": 0},
        {**LOOSE, "use_div": 0, "use_vp": 0, "vol_mult": 0},
    ],
)
def test_go_is_exactly_the_strategy_buy_signal(bars: pd.DataFrame, over: dict[str, Any]) -> None:
    strategy = registry.strategies.create(STRATEGY, over)
    prepared = strategy.prepare_frames(FrameSet(D1, {D1: bars}))
    want = prepared[COLUMNS["entry_long"]].astype(bool)
    got = evaluate(bars, params(over))["go"]
    pd.testing.assert_series_equal(got, want, check_names=False)


def test_checks_and_series_never_use_future_bars(bars: pd.DataFrame) -> None:
    p = params({**LOOSE, "use_div": 0})
    full = evaluate(bars, p)
    for cut in (300, 455):
        part = evaluate(bars.iloc[:cut], p)
        pd.testing.assert_frame_equal(part, full.iloc[:cut])


def test_vol_ratio_is_the_setup_peak_of_volume_over_its_prior_average(bars: pd.DataFrame) -> None:
    p = params(LOOSE)
    ratio = bars["volume"] / bars["volume"].rolling(p["vol_len"]).mean().shift(1)
    want = ratio.rolling(p["setup_bars"]).max()
    got = evaluate(bars, p)["vol_ratio"]
    pd.testing.assert_series_equal(got, want, check_names=False)


def test_request_validation() -> None:
    assert EmaVpCrossRequest(symbol=" niftybees ").symbol == "NIFTYBEES"
    with pytest.raises(ValidationError):
        EmaVpCrossRequest(symbol="TCS", start_year=2025, end_year=2020)
    with pytest.raises(ValidationError):
        EmaVpCrossRequest(symbol="")
    with pytest.raises(ValidationError):
        EmaVpCrossRequest(symbol="TCS", strategy="etf_trend")  # type: ignore[call-arg]
