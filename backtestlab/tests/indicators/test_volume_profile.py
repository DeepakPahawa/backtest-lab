"""Volume profile against a hand-computed fixture, plus the no-lookahead and validation rules."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core.market import IST_NAME
from backtestlab.indicators.volume_profile import (
    VolumeProfile,
    build_profile,
    histogram,
    value_area,
)


def frame(rows: Sequence[tuple[str, float, float, float]], tf: str | None) -> pd.DataFrame:
    """rows: (timestamp, high, low, volume); open = close = midpoint."""
    idx = pd.DatetimeIndex([pd.Timestamp(r[0], tz=IST_NAME) for r in rows])
    mid = [(r[1] + r[2]) / 2 for r in rows]
    df = pd.DataFrame(
        {
            "open": mid,
            "high": [r[1] for r in rows],
            "low": [r[2] for r in rows],
            "close": mid,
            "volume": [r[3] for r in rows],
        },
        index=idx,
    )
    if tf:
        df.attrs["timeframe"] = tf
    return df


# Day 1 range 100-104 in 4 rows [100,101) [101,102) [102,103) [103,104]:
#   bar 1 (100-102, 100): 50 + 50 in rows 0, 1
#   bar 2 (101-104, 300): 100 in each of rows 1, 2, 3
#   bar 3 (101 flat, 40): all in row 1
#   => [50, 190, 100, 100], total 440. POC row 1 -> 101.5.
#   Value area 70% = 308: 190, +100 (row 2 above beats 50 below) = 290, +100 (row 3) = 390.
#   => rows 1..3, VAL 101, VAH 104.
Row = tuple[str, float, float, float]

DAY0: list[Row] = [("2023-12-29 09:15", 99, 97, 50), ("2023-12-29 10:15", 98, 96, 50)]
DAY1: list[Row] = [
    ("2024-01-01 09:15", 102, 100, 100),
    ("2024-01-01 10:15", 104, 101, 300),
    ("2024-01-01 11:15", 101, 101, 40),
]
DAY2: list[Row] = [
    ("2024-01-02 09:15", 110, 105, 500),
    ("2024-01-02 10:15", 108, 106, 100),
]


def test_histogram_and_value_area_by_hand() -> None:
    bars = frame(DAY1, "1H")
    hist = histogram(
        bars["high"].to_numpy(float),
        bars["low"].to_numpy(float),
        bars["volume"].to_numpy(float),
        np.linspace(100, 104, 5),
    )
    np.testing.assert_allclose(hist, [50, 190, 100, 100])
    assert value_area(hist, 70) == (1, 1, 3)
    p = build_profile(bars, rows=4, value_area_pct=70)
    assert p is not None
    assert (p.poc, p.val, p.vah) == (101.5, 101.0, 104.0)
    assert p.volume.sum() == pytest.approx(440)


def test_indicator_gives_previous_period_only() -> None:
    out = VolumeProfile.from_config({"rows": 4}).compute(frame(DAY0 + DAY1 + DAY2, "1H"))
    assert list(out.columns) == ["poc", "vah", "val"]
    # Day 0 may be partial (input starts there), so neither day 0 nor day 1 gets a value.
    assert out.iloc[:5].isna().all().all()
    for i in (5, 6):
        assert tuple(out.iloc[i]) == (101.5, 104.0, 101.0)


def test_start_cut_mid_period_does_not_change_values() -> None:
    full = VolumeProfile.from_config({"rows": 4}).compute(frame(DAY0 + DAY1 + DAY2, "1H"))
    cut = VolumeProfile.from_config({"rows": 4}).compute(frame(DAY0[1:] + DAY1 + DAY2, "1H"))
    pd.testing.assert_frame_equal(cut.iloc[-2:], full.iloc[-2:])


def test_no_lookahead_truncation() -> None:
    """Values on a bar never change when later bars are removed."""
    rng = np.random.default_rng(7)
    idx = pd.date_range("2024-01-01 09:15", periods=7 * 20, freq="1h", tz=IST_NAME)
    idx = idx[(idx.hour >= 9) & (idx.hour <= 15)]
    close = 100 + rng.normal(0, 1, len(idx)).cumsum()
    bars = pd.DataFrame(
        {"open": close, "high": close + 1, "low": close - 1, "close": close,
         "volume": rng.integers(100, 1000, len(idx)).astype(float)},
        index=idx,
    )  # fmt: skip
    bars.attrs["timeframe"] = "1H"
    full = VolumeProfile.from_config({"rows": 10}).compute(bars)
    for cut in (10, 33, len(bars) - 5):
        part = VolumeProfile.from_config({"rows": 10}).compute(bars.iloc[:cut])
        pd.testing.assert_frame_equal(part, full.iloc[:cut])


def test_daily_bars_default_to_monthly_and_reject_daily_period() -> None:
    daily = frame(
        [("2023-12-29", 102, 100, 100), ("2024-01-30", 102, 100, 100),
         ("2024-01-31", 104, 101, 100), ("2024-02-01", 103, 102, 100)],
        "1D",
    )  # fmt: skip
    out = VolumeProfile().compute(daily)
    assert out.iloc[:3].isna().all().all()
    assert out.iloc[3].notna().all()
    with pytest.raises(ValueError, match="own profile"):
        VolumeProfile.from_config({"period": "day"}).compute(daily)


def test_zero_volume_period_is_nan_and_params_validated() -> None:
    bars = frame(DAY0 + [(t, h, lo, 0.0) for t, h, lo, _ in DAY1] + DAY2, "1H")
    assert VolumeProfile.from_config({"rows": 4}).compute(bars).isna().all().all()
    with pytest.raises(ValidationError):
        VolumeProfile.from_config({"rows": 1})
    with pytest.raises(ValidationError):
        VolumeProfile.from_config({"value_area_pct": 0})
