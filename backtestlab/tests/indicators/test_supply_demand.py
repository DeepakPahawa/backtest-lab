"""Supply/demand zones against a hand-computed fixture, plus causality (truncation) checks."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal

from backtestlab.core.market import IST_NAME
from backtestlab.indicators.supply_demand import SupplyDemand, SupplyDemandParams

NAN = np.nan


def frame(rows: Sequence[tuple[float, float, float, float]]) -> pd.DataFrame:
    """rows: (open, high, low, close)."""
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="D", tz=IST_NAME)
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)
    df["volume"] = 1.0
    return df


def choppy(n: int) -> list[tuple[float, float, float, float]]:
    """Alternating 2-wide candles around 100: ATR settles near 2."""
    return [(100, 101, 99, 100.5 if i % 2 else 99.5) for i in range(n)]


# After 20 choppy bars (ATR ~ 2): base bar 20 (range 0.4), demand impulse bar 21 (body 6),
# bar 22 retests the zone (low 100.2 <= top 100.2) and holds, bar 23 closes below the bottom.
ROWS = [
    *choppy(20),
    (100, 100.2, 99.8, 100),
    (100, 106.5, 100, 106),
    (106, 106.5, 100.1, 105),
    (105, 105, 95, 96),
]


def run(rows: Sequence[tuple[float, float, float, float]] = ROWS, **params: object) -> pd.DataFrame:
    return SupplyDemand(SupplyDemandParams(**params)).compute(frame(rows))


def test_demand_zone_forms_retests_and_breaks() -> None:
    out = run()
    assert out["zone"].iloc[21] == 1
    assert out["zone_top"].iloc[21] == 100.2
    assert out["zone_bottom"].iloc[21] == 99.8
    assert out["zone"].iloc[:21].dropna().eq(0).all()
    # Active on the impulse bar and the retest bar; the bar closing below 99.8 is not active.
    np.testing.assert_array_equal(out["demand_top"].iloc[20:24], [NAN, 100.2, 100.2, NAN])
    np.testing.assert_array_equal(out["demand_count"].iloc[20:24], [0, 1, 1, 0])
    np.testing.assert_array_equal(out["signal"].iloc[20:24], [0, 0, 1, 0])
    assert out["supply_count"].iloc[-1] == 0


def test_warmup_is_nan() -> None:
    out = run()
    assert out.iloc[:15].isna().all().all()
    assert out.iloc[15:].notna().any().any()


def test_supply_zone_is_the_mirror_image() -> None:
    mirrored = [(200 - o, 200 - lo, 200 - h, 200 - c) for o, h, lo, c in ROWS]
    out = run(mirrored)
    assert out["zone"].iloc[21] == -1
    np.testing.assert_array_equal(out["signal"].iloc[20:24], [0, 0, -1, 0])
    np.testing.assert_array_equal(out["supply_count"].iloc[20:24], [0, 1, 1, 0])


def test_no_zone_without_a_quiet_base() -> None:
    rows = [*choppy(20), (100, 103, 99, 100), (100, 106.5, 100, 106)]
    assert (run(rows)["zone"].dropna() == 0).all()


def test_max_age_retires_zone() -> None:
    rows = [*ROWS[:23], (105, 106, 104, 105)]  # quiet bar 23: zone survives unless aged out
    assert run(rows)["demand_count"].iloc[23] == 1
    assert run(rows, max_age=1)["demand_count"].iloc[23] == 0


def test_causal_under_truncation() -> None:
    rng = np.random.default_rng(7)
    close = 100 + np.cumsum(rng.normal(0, 1.5, 300))
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, 0.3, 300)
    spread = rng.uniform(0.1, 1.5, 300)
    hi = np.maximum(open_, close) + spread
    lo = np.minimum(open_, close) - spread
    rows = [
        (float(a), float(b), float(c), float(d))
        for a, b, c, d in zip(open_, hi, lo, close, strict=True)
    ]
    full = run(rows, max_base=2)
    assert (full["zone"].abs() == 1).sum() > 0
    for cut in (120, 200, 260):
        part = run(rows[:cut], max_base=2)
        assert_frame_equal(part, full.iloc[:cut])
