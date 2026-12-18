"""Smart Money Concepts indicator against a hand-worked fixture, plus causality checks."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from backtestlab.core.market import IST_NAME
from backtestlab.indicators.smc import SmartMoney, SmcParams

NAN = np.nan

# (open, high, low, close). swing=1: a pivot is confirmed one bar after it prints.
#   t=2  confirms swing high 13 (bar 1)         t=4  confirms swing low 8 (bar 3)
#   t=5  closes 13.5 > 13: bullish BOS. Impulse starts at the low of bar 3, whose last down
#        candle is bar 3 -> bullish OB [8, 11]; low5 11.5 > high3 11 leaves a bullish FVG
#   t=6  confirms swing high 14 (bar 5)         t=7  low 10.5 dips into the OB: first retest
#   t=8  confirms swing low 10.5 (bar 7); t=9 confirms swing high 13 (bar 8)
#   t=9  low 10 < 10.5 but closes 11.5: sell-side liquidity swept (bullish sweep)
#   t=10 confirms swing low 10 (bar 9)
#   t=11 closes 9.5 < 10 against the up-trend: bearish CHoCH; bearish OB = bar 10 [11, 13],
#        no gap in that impulse
BARS = [
    (10, 11, 9, 10),
    (10, 13, 9.5, 12),
    (12, 12, 10, 10.5),
    (10.5, 11, 8, 8.5),
    (8.5, 11, 8.5, 10.5),
    (11.5, 14, 11.5, 13.5),
    (13.5, 13.8, 12, 12.5),
    (12.5, 12.8, 10.5, 11),
    (11, 13, 10.8, 12.5),
    (12.5, 12.6, 10, 11.5),
    (11.5, 13, 11, 12.8),
    (12.8, 12.9, 9, 9.5),
]


def frame(rows: list[tuple[float, float, float, float]] = BARS) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="D", tz=IST_NAME)
    o, h, lo, c = (list(col) for col in zip(*rows, strict=True))
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": 1.0}, index=idx)


def run(**params: object) -> pd.DataFrame:
    return SmartMoney(SmcParams(swing=1, **params)).compute(frame())


def test_swings_are_stamped_on_the_confirming_bar() -> None:
    out = run()
    np.testing.assert_array_equal(
        out["swing_high"], [NAN, NAN, 13, NAN, NAN, NAN, 14, NAN, NAN, 13, NAN, 13]
    )
    np.testing.assert_array_equal(
        out["swing_low"], [NAN, NAN, NAN, NAN, 8, NAN, NAN, NAN, 10.5, NAN, 10, NAN]
    )


def test_bos_then_choch_and_trend() -> None:
    out = run()
    np.testing.assert_array_equal(out["bos"], [NAN, NAN, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0])
    np.testing.assert_array_equal(out["choch"], [NAN, NAN, 0, 0, 0, 0, 0, 0, 0, 0, 0, -1])
    np.testing.assert_array_equal(out["trend"], [NAN, NAN, 0, 0, 0, 1, 1, 1, 1, 1, 1, -1])
    assert out["break_level"].iloc[5] == 13
    assert out["break_level"].iloc[11] == 10  # newest broken swing, not the older 10.5


def test_sweep_wicks_beyond_a_level_but_closes_back() -> None:
    out = run()
    np.testing.assert_array_equal(out["sweep"], [NAN, NAN, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0])
    assert out["sweep_level"].iloc[9] == 10.5
    # Bar 5 pierces swing high 13 but also closes above it: that is a break, not a sweep.
    assert out["sweep"].iloc[5] == 0


def test_order_block_zone_life_cycle_and_first_retest() -> None:
    out = run()
    np.testing.assert_array_equal(out["ob"], [NAN, NAN, 0, 0, 0, 1, 0, 0, 0, 0, 0, -1])
    assert (out["ob_top"].iloc[5], out["ob_bottom"].iloc[5]) == (11, 8)
    assert (out["ob_top"].iloc[11], out["ob_bottom"].iloc[11]) == (13, 11)
    np.testing.assert_array_equal(out["ob_bull_top"].iloc[5:], [11] * 7)
    np.testing.assert_array_equal(out["ob_bull_bottom"].iloc[5:], [8] * 7)
    assert out["ob_bull_top"].iloc[:5].isna().all()
    assert out["ob_bear_top"].iloc[:11].isna().all()
    assert out["ob_bear_top"].iloc[11] == 13
    # Only the first retest (t=7) signals; t=9 dips into the zone again but the OB is spent.
    np.testing.assert_array_equal(out["ob_signal"], [NAN, NAN, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0])
    every = run(fresh_only=False)["ob_signal"]
    assert list(every.iloc[7:10]) == [1, 1, 1]  # t=8 low 10.8, t=9 low 10 are inside [8, 11]


def test_body_zone_and_fvg_filter() -> None:
    body = run(ob_body=True)
    assert (body["ob_top"].iloc[5], body["ob_bottom"].iloc[5]) == (10.5, 8.5)
    only_gapped = run(require_fvg=True)
    assert only_gapped["ob"].iloc[5] == 1  # the bullish impulse left a gap
    assert only_gapped["ob"].iloc[11] == 0  # the bearish one did not


def test_order_block_breaks_on_a_close_beyond_far_edge() -> None:
    rows = [*BARS, (9.5, 9.6, 7, 7.5)]  # closes below the OB bottom (8)
    out = SmartMoney(SmcParams(swing=1)).compute(frame(rows))
    assert out["ob_bull_top"].iloc[10] == 11
    assert np.isnan(out["ob_bull_top"].iloc[12])  # the breaking bar is not active


def test_premium_discount_range() -> None:
    out = run()
    assert out["range_high"].iloc[4] == 13
    assert out["range_low"].iloc[4] == 8
    assert out["equilibrium"].iloc[4] == 10.5
    assert out["range_pos"].iloc[7] == pytest.approx(0.5)  # close 11 in [8, 14]
    assert out["range_pos"].iloc[3] != out["range_pos"].iloc[3]  # no range yet -> NaN


def test_max_age_retires_order_block() -> None:
    out = run(max_age=2)  # active on the formation bar and two more
    assert out["ob_bull_top"].iloc[7] == 11
    assert np.isnan(out["ob_bull_top"].iloc[8])


def test_warmup_is_nan_and_index_aligned() -> None:
    bars = frame()
    out = SmartMoney(SmcParams(swing=1)).compute(bars)
    assert out.index.equals(bars.index)
    assert SmartMoney(SmcParams(swing=3)).warmup_bars == 6
    assert out.iloc[:2].isna().all().all()


@pytest.mark.parametrize(
    "params",
    [{}, {"swing": 2, "require_fvg": True}, {"swing": 5, "fresh_only": False, "max_age": 20}],
)
def test_no_lookahead_truncation(params: dict[str, object]) -> None:
    rng = np.random.default_rng(11)
    close = 100 + np.cumsum(rng.normal(0, 1.5, 400))
    spread = rng.uniform(0.2, 2.0, 400)
    idx = pd.date_range("2023-01-02", periods=400, freq="D", tz=IST_NAME)
    bars = pd.DataFrame(
        {
            "open": close + rng.normal(0, 0.5, 400),
            "high": close + spread,
            "low": close - spread,
            "close": close,
        },
        index=idx,
    )
    ind = SmartMoney(SmcParams(**params))
    full = ind.compute(bars)
    assert (full["bos"].abs() + full["choch"].abs()).sum() > 5  # the check bites
    for k in (60, 150, 330):
        assert_frame_equal(ind.compute(bars.iloc[:k]), full.iloc[:k])
