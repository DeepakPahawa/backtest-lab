"""VWAP against hand-computed values: session reset intraday, anchors on daily bars, bands."""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core.market import IST_NAME
from backtestlab.indicators.vwap import VWAP, bar_kind


def frame(rows: list[tuple[str, float, float, float, float]], tf: str | None) -> pd.DataFrame:
    """rows: (timestamp, high, low, close, volume); open = close."""
    idx = pd.DatetimeIndex([pd.Timestamp(r[0], tz=IST_NAME) for r in rows])
    df = pd.DataFrame(
        {
            "open": [r[3] for r in rows],
            "high": [r[1] for r in rows],
            "low": [r[2] for r in rows],
            "close": [r[3] for r in rows],
            "volume": [r[4] for r in rows],
        },
        index=idx,
    )
    if tf:
        df.attrs["timeframe"] = tf
    return df


# Two sessions of 1H bars. Typical prices (h+l+c)/3 and volumes:
#   2024-01-01: 100 x100, 103 x200, 101 x100      2024-01-02: 108 x50, 106 x150
INTRADAY = frame(
    [
        ("2024-01-01 09:15", 102, 98, 100, 100),
        ("2024-01-01 10:15", 106, 100, 103, 200),
        ("2024-01-01 11:15", 104, 98, 101, 100),
        ("2024-01-02 09:15", 111, 105, 108, 50),
        ("2024-01-02 10:15", 110, 102, 106, 150),
    ],
    "1H",
)


def test_session_vwap_resets_each_session() -> None:
    # Day 1: 100; (100*100 + 103*200)/300 = 102; (30600 + 10100)/400 = 101.75
    # Day 2 restarts: 108; (108*50 + 106*150)/200 = 106.5
    out = VWAP().compute(INTRADAY)
    assert isinstance(out, pd.Series)
    assert out.name == "vwap"
    np.testing.assert_allclose(out.to_numpy(), [100.0, 102.0, 101.75, 108.0, 106.5], atol=1e-12)


def test_session_vwap_bands() -> None:
    # bar 2: E[p^2] = (100*100^2 + 200*103^2)/300 = 10406, minus 102^2 -> var 2
    # bar 3: E[p^2] = 4141900/400 = 10354.75, minus 101.75^2 = 10353.0625 -> var 1.6875
    out = VWAP.from_config({"bands": [2, 1]}).compute(INTRADAY)
    assert isinstance(out, pd.DataFrame)
    assert list(out.columns) == ["vwap", "upper_1", "lower_1", "upper_2", "lower_2"]
    sd = np.array([0.0, math.sqrt(2.0), math.sqrt(1.6875), 0.0, math.sqrt(0.75)])
    # day 2 bar 2: E[p^2] = (50*108^2 + 150*106^2)/200 = 11343, minus 106.5^2 -> var 0.75
    np.testing.assert_allclose(out["upper_1"], out["vwap"] + sd, atol=1e-9)
    np.testing.assert_allclose(out["lower_2"], out["vwap"] - 2 * sd, atol=1e-9)


def test_source_is_selectable() -> None:
    out = VWAP.from_config({"source": "close"}).compute(INTRADAY)
    # closes 100, 103, 101 -> (10000 + 20600)/300 = 102, (30600 + 10100)/400 = 101.75
    assert out.iloc[1] == pytest.approx(102.0)
    out = VWAP.from_config({"source": "high"}).compute(INTRADAY)
    assert out.iloc[1] == pytest.approx((102 * 100 + 106 * 200) / 300)


# Daily bars across a month end; typical price 100, 110, 200 with volume 1, 1, 3.
DAILY = frame(
    [
        ("2024-01-30", 101, 99, 100, 1),
        ("2024-01-31", 111, 109, 110, 1),
        ("2024-02-01", 201, 199, 200, 3),
    ],
    "1D",
)


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, [100.0, 105.0, 200.0]),  # auto on 1D -> month: resets on Feb 1
        ({"anchor": "month"}, [100.0, 105.0, 200.0]),
        ({"anchor": "week"}, [100.0, 105.0, (100 + 110 + 600) / 5]),  # Tue..Thu, one week
        ({"anchor": "quarter"}, [100.0, 105.0, 162.0]),
        ({"anchor": "year"}, [100.0, 105.0, 162.0]),
        (
            {"anchor": "custom_date", "anchor_date": "2024-01-31"},
            [math.nan, 110.0, (110 + 600) / 4],
        ),
    ],
)
def test_anchored_vwap_on_daily(params: dict[str, object], expected: list[float]) -> None:
    out = VWAP.from_config(params).compute(DAILY)
    np.testing.assert_allclose(out.to_numpy(), expected, atol=1e-12, equal_nan=True)


def test_auto_anchor_per_timeframe() -> None:
    v = VWAP()
    assert v.resolve_anchor(INTRADAY) == "session"
    assert v.resolve_anchor(DAILY) == "month"
    for tf, anchor in (("4H", "session"), ("1W", "quarter"), ("1M", "year")):
        df = DAILY.copy()
        df.attrs["timeframe"] = tf
        assert v.resolve_anchor(df) == anchor


@pytest.mark.parametrize(
    ("tf", "anchor"),
    [("1D", "session"), ("1W", "session"), ("1W", "week"), ("1M", "month"), ("1M", "week")],
)
def test_anchor_that_resets_every_bar_is_rejected(tf: str, anchor: str) -> None:
    df = DAILY.copy()
    df.attrs["timeframe"] = tf
    with pytest.raises(ValueError, match="resets on every"):
        VWAP.from_config({"anchor": anchor}).compute(df)


def test_timeframe_inferred_without_attrs() -> None:
    assert bar_kind(frame([("2024-01-01 09:15", 2, 1, 1, 1), ("2024-01-01 10:15", 2, 1, 1, 1)],
                          None)) == "intraday"  # fmt: skip
    plain = DAILY.copy()
    plain.attrs = {}
    assert bar_kind(plain) == "1D"
    for freq, kind in (("7D", "1W"), ("MS", "1M")):
        idx = pd.date_range("2024-01-01", periods=6, freq=freq, tz=IST_NAME)
        bars = plain.iloc[[0] * 6].set_axis(idx)
        bars.attrs = {}
        assert bar_kind(bars) == kind


def test_zero_volume_is_nan() -> None:
    df = INTRADAY.copy()
    df["volume"] = 0.0
    assert VWAP().compute(df).isna().all()


def test_params_validation() -> None:
    with pytest.raises(ValidationError, match="anchor_date is required"):
        VWAP.from_config({"anchor": "custom_date"})
    with pytest.raises(ValidationError, match="anchor_date is required"):
        VWAP.from_config({"anchor": "month", "anchor_date": date(2024, 1, 1)})
    with pytest.raises(ValidationError, match="positive"):
        VWAP.from_config({"bands": [0]})
    with pytest.raises(ValidationError):
        VWAP.from_config({"anchor": "decade"})
    assert VWAP().params.source.value == "hlc3"
    assert VWAP().warmup_bars == 0


def test_h4_session_vwap_on_loader_bars() -> None:
    """4H bars from the loader carry the session's full volume, so the 13:15 bar's VWAP
    combines both 4H bars of the day and the next session restarts."""
    df = frame(
        [
            ("2024-01-01 09:15", 102, 98, 100, 400),
            ("2024-01-01 13:15", 112, 108, 110, 100),
            ("2024-01-02 09:15", 121, 119, 120, 10),
        ],
        "4H",
    )
    out = VWAP().compute(df)
    np.testing.assert_allclose(out.to_numpy(), [100.0, (40000 + 11000) / 500, 120.0])
