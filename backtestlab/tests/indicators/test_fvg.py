"""Fair Value Gap against a hand-computed fixture, plus causality (truncation) checks."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from backtestlab.core.market import IST_NAME
from backtestlab.indicators.fvg import FairValueGap, FvgParams

NAN = np.nan

# (high, low) per bar; close is the midpoint. Hand-worked:
#   t=2 bullish gap [10, 12]  (low2 12 > high0 10)
#   t=4 low 11.5 enters it (touch) but does not reach 11 (half) or 10 (full)
#   t=5 bearish gap A [12, 13] (high5 12 < low3 13); low 9 trades through the bull gap
#   t=6 bearish gap B [10, 11.5] (high6 10 < low4 11.5)
#   t=7 high 11 enters B (touch, half 10.75) but not its top 11.5 (full); A is untouched
HL = [(10, 8), (14, 9), (16, 12), (15, 13), (14, 11.5), (12, 9), (10, 6), (11, 8)]


def frame(hl: Sequence[tuple[float, float]]) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(hl), freq="D", tz=IST_NAME)
    high = [h for h, _ in hl]
    low = [lo for _, lo in hl]
    mid = [(h + lo) / 2 for h, lo in hl]
    return pd.DataFrame(
        {"open": mid, "high": high, "low": low, "close": mid, "volume": 1.0}, index=idx
    )


def run(**params: object) -> pd.DataFrame:
    return FairValueGap(FvgParams(**params)).compute(frame(HL))


def test_touch_mitigation_tracks_nearest_active_gap() -> None:
    out = run()
    np.testing.assert_array_equal(out["fvg"], [NAN, NAN, 1, 0, 0, -1, -1, 0])
    np.testing.assert_array_equal(out["fvg_top"], [NAN, NAN, 12, NAN, NAN, 13, 11.5, NAN])
    np.testing.assert_array_equal(out["fvg_bottom"], [NAN, NAN, 10, NAN, NAN, 12, 10, NAN])
    # The bull gap is retired on the bar that touches it (t=4), not before.
    np.testing.assert_array_equal(out["bull_top"], [NAN, NAN, 12, 12, NAN, NAN, NAN, NAN])
    np.testing.assert_array_equal(out["bull_bottom"], [NAN, NAN, 10, 10, NAN, NAN, NAN, NAN])
    np.testing.assert_array_equal(out["bull_count"], [NAN, NAN, 1, 1, 0, 0, 0, 0])
    # Latest bearish gap wins while active; A reappears as nearest once B is mitigated at t=7.
    np.testing.assert_array_equal(out["bear_top"], [NAN, NAN, NAN, NAN, NAN, 13, 11.5, 13])
    np.testing.assert_array_equal(out["bear_bottom"], [NAN, NAN, NAN, NAN, NAN, 12, 10, 12])
    np.testing.assert_array_equal(out["bear_count"], [NAN, NAN, 0, 0, 0, 1, 2, 1])


@pytest.mark.parametrize("mode", ["half", "full"])
def test_deeper_mitigation_keeps_gap_alive_longer(mode: str) -> None:
    out = run(mitigation=mode)
    # Bull gap survives the t=4 touch (low 11.5) and dies when low 9 prints at t=5.
    np.testing.assert_array_equal(out["bull_count"], [NAN, NAN, 1, 1, 1, 0, 0, 0])
    np.testing.assert_array_equal(out["bull_top"][2:5], [12, 12, 12])


def test_bear_gap_full_vs_half() -> None:
    # B's top is 11.5: high 11 at t=7 reaches the half level (10.75) but not the far edge.
    assert run(mitigation="half")["bear_count"].iloc[7] == 1
    assert run(mitigation="full")["bear_count"].iloc[7] == 2


def test_max_age_retires_gap() -> None:
    out = run(max_age=1)  # active on t and t+1 only
    np.testing.assert_array_equal(out["bull_count"], [NAN, NAN, 1, 1, 0, 0, 0, 0])
    out = run(mitigation="full", max_age=1)
    assert out["bull_count"].iloc[4] == 0


def test_size_filter_drops_small_gaps() -> None:
    bars = frame(HL * 3)  # long enough for ATR(3) to warm up
    unfiltered = FairValueGap(FvgParams()).compute(bars)
    huge = FairValueGap(FvgParams(min_size_atr=10, atr_length=3)).compute(bars)
    assert (unfiltered["fvg"].abs() == 1).any()
    assert (huge["fvg"].dropna() == 0).all()
    assert FairValueGap(FvgParams(min_size_atr=1, atr_length=3)).warmup_bars == 3


def test_warmup_is_nan_and_index_aligned() -> None:
    bars = frame(HL)
    out = FairValueGap(FvgParams()).compute(bars)
    assert out.index.equals(bars.index)
    assert out.iloc[:2].isna().all().all()
    assert not out["fvg"].iloc[2:].isna().any()


@pytest.mark.parametrize(
    "params",
    [{}, {"mitigation": "full", "min_size_atr": 0.3}, {"mitigation": "half", "max_age": 5}],
)
def test_no_lookahead_truncation(params: dict[str, object]) -> None:
    rng = np.random.default_rng(7)
    close = 100 + np.cumsum(rng.normal(0, 1.5, 300))
    spread = rng.uniform(0.2, 2.0, 300)
    idx = pd.date_range("2023-01-02", periods=300, freq="D", tz=IST_NAME)
    bars = pd.DataFrame(
        {"open": close, "high": close + spread, "low": close - spread, "close": close}, index=idx
    )
    ind = FairValueGap(FvgParams(**params))
    full = ind.compute(bars)
    for k in (40, 120, 250):
        assert_frame_equal(ind.compute(bars.iloc[:k]), full.iloc[:k])


# (open, high, low, close). Hand-worked bullish gap formed on t=4:
#   candle 1 = t=2 (high 10.5), candle 2 = t=3 (body 2.2 of range 2.6 = 0.846, TR(t=2) = 1.0),
#   candle 3 = t=4 (low 11, close 13.2) -> zone [10.5, 11], mid 10.75.
#   t=5 low 11.8 does not touch; t=6 low 10.9 is the first retest (still fresh); t=7 touches
#   again (no longer fresh); t=8 low 10.2 trades through 10.5 (full mitigation).
OHLC = [
    (10, 10.5, 9.5, 10),
    (10, 10.4, 9.6, 10.1),
    (10, 10.5, 9.5, 10),
    (10.6, 13, 10.4, 12.8),
    (12.8, 13.5, 11, 13.2),
    (13, 13.2, 11.8, 12),
    (12, 12.2, 10.9, 11.5),
    (11.5, 11.8, 10.8, 11),
    (11, 11.2, 10.2, 10.5),
]


def ohlc_frame(rows: Sequence[tuple[float, float, float, float]]) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(rows), freq="D", tz=IST_NAME)
    o, h, lo, c = (list(x) for x in zip(*rows, strict=True))
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": 1.0}, index=idx)


def quality(
    rows: Sequence[tuple[float, float, float, float]] = OHLC, **params: object
) -> pd.DataFrame:
    p = FvgParams.model_validate({"mitigation": "full", **params})
    return FairValueGap(p).compute(ohlc_frame(rows))


def test_mid_and_first_retest_flag() -> None:
    out = quality()
    np.testing.assert_array_equal(out["fvg"], [NAN, NAN, 0, 0, 1, 0, 0, 0, 0])
    np.testing.assert_array_equal(out["bull_mid"], [NAN] * 4 + [10.75] * 4 + [NAN])
    np.testing.assert_array_equal(out["bull_fresh"], [NAN] * 4 + [1, 1, 1, 0, NAN])
    np.testing.assert_array_equal(out["bear_fresh"], [NAN] * 9)


def test_touch_mitigation_is_fresh_until_it_ends() -> None:
    out = FairValueGap(FvgParams()).compute(ohlc_frame(OHLC))
    # touch mitigation retires the gap on the t=6 retest, so it is fresh on every active bar
    np.testing.assert_array_equal(out["bull_fresh"], [NAN] * 4 + [1, 1] + [NAN] * 3)


@pytest.mark.parametrize(("pct", "kept"), [(0.8, True), (0.9, False)])
def test_body_share_filter(pct: float, kept: bool) -> None:
    assert bool(quality(min_body_pct=pct)["fvg"].iloc[4] == 1) is kept


@pytest.mark.parametrize(("mult", "kept"), [(2.0, True), (2.5, False)])
def test_displacement_filter_uses_the_atr_before_the_impulse(mult: float, kept: bool) -> None:
    # ATR(1) on candle 1 (t=2) is its true range 1.0; the impulse body is 2.2
    out = quality(displacement_atr=mult, atr_length=1)
    assert bool(out["fvg"].iloc[4] == 1) is kept


def test_displacement_needs_a_candle_in_the_gap_direction() -> None:
    rows = list(OHLC)
    rows[3] = (12.8, 13, 10.4, 10.6)  # same range, but a down candle in the middle
    assert quality(rows, min_body_pct=0.5)["fvg"].iloc[4] == 0


@pytest.mark.parametrize(("look", "kept"), [(2, True), (3, False)])
def test_break_of_structure_filter(look: int, kept: bool) -> None:
    rows = list(OHLC)
    rows[0] = (10, 14, 9.5, 10)  # an older high of 14 that close 13.2 does not break
    out = quality(rows, bos_lookback=look)
    assert bool(out["fvg"].iloc[4] == 1) is kept
    assert FairValueGap(FvgParams(bos_lookback=look)).warmup_bars == look + 2


def test_quality_filters_never_look_ahead() -> None:
    rng = np.random.default_rng(11)
    close = 100 + np.cumsum(rng.normal(0, 1.5, 300))
    opens = close + rng.normal(0, 1.2, 300)
    spread = rng.uniform(0.2, 2.0, 300)
    idx = pd.date_range("2023-01-02", periods=300, freq="D", tz=IST_NAME)
    bars = pd.DataFrame(
        {
            "open": opens,
            "high": np.maximum(opens, close) + spread,
            "low": np.minimum(opens, close) - spread,
            "close": close,
        },
        index=idx,
    )
    params = FvgParams(
        mitigation="full", min_size_atr=0.05, displacement_atr=0.3, min_body_pct=0.3, bos_lookback=5
    )
    ind = FairValueGap(params)
    full = ind.compute(bars)
    assert (full["fvg"] == 1).any()
    for k in (40, 120, 250):
        assert_frame_equal(ind.compute(bars.iloc[:k]), full.iloc[:k])


def _gap_rows(
    c1: tuple[float, float], c2: tuple[float, float], c3: tuple[float, float]
) -> list[tuple[float, float, float, float]]:
    """Three candles as (open, close); the bullish gap is [10, 12] (high 1 is 10, low 3 is 12)."""
    return [
        (c1[0], 10.0, 8.0, c1[1]),
        (c2[0], 14.0, 10.0, c2[1]),
        (c3[0], 16.0, 12.0, c3[1]),
    ]


GREEN, RED = (9.0, 9.5), (9.5, 9.0)


@pytest.mark.parametrize(
    ("colours", "kept"),
    [
        ((GREEN, GREEN, GREEN), True),
        ((RED, GREEN, GREEN), False),  # candle 1 red
        ((GREEN, RED, GREEN), False),  # candle 2 red
        ((GREEN, GREEN, RED), False),  # candle 3 red
    ],
)
def test_green_candles_drops_gaps_with_a_red_candle(
    colours: tuple[tuple[float, float], ...], kept: bool
) -> None:
    rows = _gap_rows(*colours)
    plain = quality(rows)
    assert plain["fvg"].iloc[2] == 1  # the textbook gap is there whatever the colours
    green = quality(rows, green_candles=True)
    assert bool(green["fvg"].iloc[2] == 1) is kept
    assert bool(green["bull_count"].iloc[2] > 0) is kept
    assert bool(np.isnan(green["bull_top"].iloc[2])) is (not kept)


def test_green_candles_off_is_the_default() -> None:
    rows = _gap_rows(RED, RED, RED)
    assert_frame_equal(quality(rows), quality(rows, green_candles=False))
