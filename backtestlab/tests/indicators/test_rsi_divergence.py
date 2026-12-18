"""`rsi_div`: regular / hidden RSI divergence, stamped on the pivot's confirmation bar."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.indicators.rsi_divergence import RsiDivergence, RsiDivParams
from backtestlab.sdk.testing import synthetic_frames


def frame(close: list[float]) -> pd.DataFrame:
    c = np.asarray(close, dtype=float)
    idx = pd.date_range("2024-01-01", periods=len(c), freq="D", tz="Asia/Kolkata")
    return pd.DataFrame(
        {"open": c, "high": c + 0.5, "low": c - 0.5, "close": c, "volume": 1e6}, index=idx
    )


def divergence_bars() -> pd.DataFrame:
    """Sharp drop to a low of 90 (bar 27), bounce, slow choppy drop to 89 (bar 43), rally."""
    drop2 = np.array([99, 97, 98, 95, 96, 93, 94, 91, 92, 89], dtype=float)
    parts = [
        np.linspace(100, 110, 20),
        np.linspace(110, 90, 8),
        np.linspace(92, 100, 6),
        drop2,
        np.linspace(91, 100, 8),
    ]
    return frame([float(x) for x in np.concatenate(parts)])


PARAMS = RsiDivParams(pivot_left=3, pivot_right=2, min_gap=5, os_level=100)


def test_registered() -> None:
    assert "rsi_div" in registry.indicators.names()


def test_regular_bullish_divergence_on_confirmation_bar() -> None:
    out = RsiDivergence(PARAMS).compute(divergence_bars())
    hits = np.flatnonzero(out["bull"].to_numpy() == 1)
    assert list(hits) == [45]  # low at bar 43 + pivot_right 2
    assert out["bull_low"].iloc[45] == pytest.approx(88.5)
    assert out["bull_age"].iloc[44] != out["bull_age"].iloc[44]  # NaN before the first one
    assert out["bull_age"].iloc[45] == 0
    assert out["bull_age"].iloc[48] == 3
    assert out["hidden_bull"].iloc[45] == 0


def test_os_level_filters_regular_divergence() -> None:
    strict = RsiDivParams(pivot_left=3, pivot_right=2, min_gap=5, os_level=5)
    out = RsiDivergence(strict).compute(divergence_bars())
    assert out["bull"].sum() == 0


def test_warmup_is_nan() -> None:
    out = RsiDivergence(PARAMS).compute(divergence_bars())
    w = RsiDivergence(PARAMS).warmup_bars
    assert out.iloc[:w].isna().all().all()
    assert out.iloc[w:]["bull"].notna().all()


def test_min_gap_above_max_gap_is_rejected() -> None:
    with pytest.raises(ValueError, match="min_gap"):
        RsiDivParams(min_gap=50, max_gap=10)


def test_never_looks_ahead() -> None:
    """Every row computed on the full series equals the last row computed on bars up to it."""
    bars = synthetic_frames(Timeframe.D1, (), cycle_bars=60, cycle_amp=0.08)[Timeframe.D1]
    bars = bars.iloc[:260]
    ind = RsiDivergence(RsiDivParams(pivot_left=3, pivot_right=2))
    full = ind.compute(bars)
    assert full[["bull", "hidden_bull", "bear", "hidden_bear"]].sum().sum() > 0
    for t in range(ind.warmup_bars, len(bars), 7):
        part = ind.compute(bars.iloc[: t + 1]).iloc[-1]
        pd.testing.assert_series_equal(part, full.iloc[t], check_names=False)


@pytest.mark.parametrize("right", [1, 3, 8])
def test_never_looks_ahead_at_the_series_end(right: int) -> None:
    """Bar by bar over the last rows, including min_gap below pivot_right."""
    bars = synthetic_frames(Timeframe.D1, (), cycle_bars=40, cycle_amp=0.08)[Timeframe.D1]
    bars = bars.iloc[:200]
    ind = RsiDivergence(RsiDivParams(pivot_left=3, pivot_right=right, min_gap=1))
    full = ind.compute(bars)
    for t in range(len(bars) - 30, len(bars)):
        part = ind.compute(bars.iloc[: t + 1]).iloc[-1]
        pd.testing.assert_series_equal(part, full.iloc[t], check_names=False)
