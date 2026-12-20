"""Entry filters: every filter parses, fires on some bars, and never looks ahead."""

from __future__ import annotations

import pandas as pd
import pytest

from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.expr import Evaluator, parse
from backtestlab.sdk.testing import synthetic_frames
from backtestlab.services import trend_filters

D1 = Timeframe.D1
WITHIN = 5


@pytest.fixture(scope="module")
def bars() -> pd.DataFrame:
    frames = synthetic_frames(D1, (), cycle_bars=60, cycle_amp=0.08)
    return frames[D1]


def truth(bars: pd.DataFrame, name: str, within: int = WITHIN) -> pd.Series:
    text = trend_filters.FILTERS[name].expression(within)
    fs = FrameSet(D1, {D1: bars})
    out = Evaluator(fs, {}, text=text).condition(parse(text.lower()), D1)
    return pd.Series(out, index=bars.index).astype(bool)


@pytest.mark.parametrize("name", list(trend_filters.FILTERS))
def test_filter_is_sometimes_true_and_sometimes_false(bars: pd.DataFrame, name: str) -> None:
    got = truth(bars, name)
    assert 0 < got.sum() < len(got), name


@pytest.mark.parametrize("name", list(trend_filters.FILTERS))
def test_filter_never_uses_future_bars(bars: pd.DataFrame, name: str) -> None:
    full = truth(bars, name)
    for cut in (400, 517, 700):
        part = truth(bars.iloc[:cut], name)
        pd.testing.assert_series_equal(part, full.iloc[:cut], check_names=False, obj=name)


def test_span_is_within_plus_one() -> None:
    f = trend_filters.FILTERS["volume_surge"]
    assert f.expression(7) == "highest(volume / average(volume, 20)[1], 8) >= 1.5"
    assert f.expression(0).endswith(", 1) >= 1.5")


def test_volume_surge_matches_a_hand_computed_ratio(bars: pd.DataFrame) -> None:
    ratio = bars["volume"] / bars["volume"].rolling(20).mean().shift(1)
    want = ratio.rolling(WITHIN + 1).max() >= 1.5
    got = truth(bars, "volume_surge")
    valid = ratio.rolling(WITHIN + 1).max().notna()
    pd.testing.assert_series_equal(got[valid], want[valid], check_names=False)


def test_vp_reclaim_needs_a_dip_below_val_and_a_close_above(bars: pd.DataFrame) -> None:
    from backtestlab.indicators.volume_profile import VolumeProfile

    vp = VolumeProfile(VolumeProfile.params_model()).compute(bars)
    dipped = bars["low"].rolling(WITHIN + 1).min() < vp["val"]
    want = dipped & (bars["close"] > vp["val"])
    got = truth(bars, "vp_val_reclaim")
    assert got.equals(want.fillna(False).astype(bool))


def test_ema_9_26_is_fast_ema_above_slow_ema(bars: pd.DataFrame) -> None:
    c = bars["close"]
    want = c.ewm(span=9, adjust=False).mean() > c.ewm(span=26, adjust=False).mean()
    got = truth(bars, "ema_9_26")
    pd.testing.assert_series_equal(got.iloc[60:], want.iloc[60:], check_names=False)
    assert truth(bars, "ema_9_26", 1).equals(got)  # ignores N


def test_rsi_above_matches_rsi14_over_the_level(bars: pd.DataFrame) -> None:
    from backtestlab.indicators.rsi import RSI, RsiParams

    rsi = RSI(RsiParams(length=14)).compute(bars)
    f = trend_filters.FILTERS["rsi_above"]
    valid = rsi.notna()

    def got(level: float | None) -> pd.Series:
        text = f.expression(WITHIN, level)
        fs = FrameSet(D1, {D1: bars})
        out = Evaluator(fs, {}, text=text).condition(parse(text.lower()), D1)
        return pd.Series(out, index=bars.index).astype(bool)

    pd.testing.assert_series_equal(got(55)[valid], (rsi > 55)[valid], check_names=False)
    pd.testing.assert_series_equal(got(None)[valid], (rsi > 0)[valid], check_names=False)
    assert f.expression(1, 50) == f.expression(30, 50)  # ignores N
