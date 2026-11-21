"""Each chart pattern on a clean synthetic example, plus negatives and no-lookahead checks."""

from __future__ import annotations

from typing import Any, cast

import numpy as np
import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.enums import Side
from backtestlab.core.interfaces import PatternEvent
from backtestlab.tests.patterns.synth import path
from backtestlab.tests.patterns.test_pivots import random_bars

PIVOTS_3 = {"pivot_threshold_pct": 3.0}

# name -> (waypoints, params, expected direction, expected breakout bar)
CASES: dict[str, tuple[list[tuple[int, float]], dict[str, Any], Side, int]] = {
    "double_top": (
        [(0, 100), (30, 130), (45, 115), (60, 130), (85, 100)],
        PIVOTS_3,
        Side.SHORT,
        73,
    ),
    "double_bottom": (
        [(0, 130), (30, 100), (45, 115), (60, 100), (85, 130)],
        PIVOTS_3,
        Side.LONG,
        73,
    ),
    "triple_top": (
        [(0, 100), (25, 130), (35, 117), (50, 130), (60, 117), (75, 130), (100, 100)],
        PIVOTS_3,
        Side.SHORT,
        87,
    ),
    "triple_bottom": (
        [(0, 130), (25, 100), (35, 113), (50, 100), (60, 113), (75, 100), (100, 130)],
        PIVOTS_3,
        Side.LONG,
        87,
    ),
    "head_and_shoulders": (
        [(0, 100), (20, 120), (30, 110), (45, 135), (60, 110), (75, 120), (100, 95)],
        PIVOTS_3,
        Side.SHORT,
        86,
    ),
    "inverse_head_and_shoulders": (
        [(0, 135), (20, 115), (30, 125), (45, 100), (60, 125), (75, 115), (100, 140)],
        PIVOTS_3,
        Side.LONG,
        86,
    ),
    "ascending_triangle": (
        [(0, 100), (10, 120), (20, 104), (30, 120), (40, 109), (50, 120), (58, 113), (70, 132)],
        PIVOTS_3,
        Side.LONG,
        63,
    ),
    "descending_triangle": (
        [(0, 130), (10, 100), (20, 124), (30, 100), (40, 118), (50, 100), (58, 107), (70, 88)],
        PIVOTS_3,
        Side.SHORT,
        63,
    ),
    "symmetrical_triangle": (
        [(0, 100), (10, 130), (20, 104), (30, 126), (40, 108), (50, 122), (58, 112), (70, 135)],
        PIVOTS_3,
        Side.LONG,
        63,
    ),
    "rising_wedge": (
        [(0, 100), (10, 120), (20, 110), (30, 128), (40, 120), (50, 134), (58, 128), (70, 110)],
        PIVOTS_3,
        Side.SHORT,
        58,
    ),
    "falling_wedge": (
        [(0, 134), (10, 114), (20, 124), (30, 106), (40, 114), (50, 100), (58, 106), (70, 124)],
        PIVOTS_3,
        Side.LONG,
        58,
    ),
    "rectangle": (
        [
            (0, 100),
            (10, 120),
            (20, 100),
            (30, 120),
            (40, 100),
            (50, 120),
            (60, 100),
            (70, 120),
            (80, 135),
        ],
        PIVOTS_3,
        Side.LONG,
        71,
    ),
    "channel_up": (
        [
            (0, 100),
            (10, 120),
            (20, 110),
            (30, 130),
            (40, 120),
            (50, 140),
            (60, 130),
            (70, 150),
            (80, 120),
        ],
        PIVOTS_3,
        Side.SHORT,
        75,
    ),
    "channel_down": (
        [
            (0, 150),
            (10, 130),
            (20, 140),
            (30, 120),
            (40, 130),
            (50, 110),
            (60, 120),
            (70, 100),
            (80, 130),
        ],
        PIVOTS_3,
        Side.LONG,
        75,
    ),
    "cup_and_handle": (
        [
            (0, 100),
            (5, 130),
            (15, 112),
            (25, 104),
            (35, 112),
            (45, 130),
            (52, 122),
            (58, 124),
            (65, 140),
        ],
        PIVOTS_3,
        Side.LONG,
        61,
    ),
    "bull_flag": ([(0, 100), (20, 100), (30, 125), (37, 120), (40, 130)], {}, Side.LONG, 38),
    "bear_flag": ([(0, 125), (20, 125), (30, 100), (37, 105), (40, 95)], {}, Side.SHORT, 38),
    "bull_pennant": (
        [
            (0, 100),
            (20, 100),
            (30, 125),
            (31, 121),
            (32, 124),
            (33, 121.8),
            (34, 123.6),
            (35, 122.2),
            (36, 123.2),
            (37, 122.6),
            (40, 130),
        ],
        {},
        Side.LONG,
        38,
    ),
    "bear_pennant": (
        [
            (0, 125),
            (20, 125),
            (30, 100),
            (31, 104),
            (32, 101),
            (33, 103.2),
            (34, 101.4),
            (35, 102.8),
            (36, 101.8),
            (37, 102.4),
            (40, 95),
        ],
        {},
        Side.SHORT,
        38,
    ),
}


def detect(
    name: str, bars: pd.DataFrame, params: dict[str, Any] | None = None
) -> list[PatternEvent]:
    return registry.patterns.create(name, params or {}).detect(bars)


@pytest.mark.parametrize("name", sorted(CASES))
def test_detects_clean_example(name: str) -> None:
    waypoints, params, direction, breakout = CASES[name]
    bars = path(waypoints)
    events = detect(name, bars, params)
    assert len(events) == 1, events
    e = events[0]
    assert e.pattern == name
    assert e.direction is direction
    assert bars.index.get_loc(e.timestamp) == breakout
    assert e.confirmed_at == e.timestamp
    # geometry: the breakout closed beyond the level, target beyond it, stop on the other side
    assert e.level is not None
    assert e.target is not None
    assert e.invalidation is not None
    close = float(bars["close"].iloc[breakout])
    if direction is Side.LONG:
        assert e.invalidation < e.level < e.target
        assert close > e.level
    else:
        assert e.target < e.level < e.invalidation
        assert close < e.level
    assert 0 < e.confidence <= 1
    assert e.start is not None
    assert e.end is not None
    assert e.start <= e.end < e.timestamp
    assert all(p.timestamp <= e.timestamp for p in e.points)


@pytest.mark.parametrize("name", sorted(CASES))
def test_confirmation_uses_no_future_bars(name: str) -> None:
    """Cut the data at the breakout bar: same event. Cut one bar earlier: no event."""
    waypoints, params, _direction, breakout = CASES[name]
    bars = path(waypoints)
    (full,) = detect(name, bars, params)
    assert detect(name, bars.iloc[: breakout + 1], params) == [full]
    assert detect(name, bars.iloc[:breakout], params) == []


def test_head_and_shoulders_levels() -> None:
    waypoints, params, _, _breakout = CASES["head_and_shoulders"]
    bars = path(waypoints)
    (e,) = detect("head_and_shoulders", bars, params)
    pts = {p.label: p for p in e.points}
    assert list(pts) == ["left_shoulder", "neck1", "head", "neck2", "right_shoulder"]
    assert pts["head"].price == pytest.approx(135 * 1.002)
    assert e.invalidation == pytest.approx(pts["right_shoulder"].price)
    neck = e.lines[0]
    assert neck.label == "neckline"
    assert e.level == pytest.approx(neck.end_price)
    # measured move: neckline minus head height above the neckline
    assert e.level is not None
    assert e.target == pytest.approx(e.level - (pts["head"].price - 110 * 0.998), abs=0.5)


def test_double_top_needs_matching_peaks() -> None:
    bars = path([(0, 100), (30, 130), (45, 115), (60, 140), (85, 100)])
    assert detect("double_top", bars, PIVOTS_3) == []


def test_head_must_be_highest() -> None:
    bars = path([(0, 100), (20, 125), (30, 110), (45, 124), (60, 110), (75, 125), (100, 95)])
    assert detect("head_and_shoulders", bars, PIVOTS_3) == []


def test_wrong_side_break_invalidates() -> None:
    # ascending triangle that breaks DOWN: bullish pattern invalidated, nothing reported
    bars = path(
        [(0, 100), (10, 120), (20, 104), (30, 120), (40, 109), (50, 120), (58, 113), (70, 95)]
    )
    assert detect("ascending_triangle", bars, PIVOTS_3) == []


def test_breakout_must_come_within_window() -> None:
    _waypoints, params, _, _ = CASES["double_top"]
    late = [(0, 100), (30, 130), (45, 115), (60, 130), (65, 124), (120, 124), (140, 100)]
    assert detect("double_top", path(late), params) == []
    assert detect("double_top", path(late), {**params, "max_breakout_bars": 120})


def test_volume_confirmation() -> None:
    waypoints, params, _, breakout = CASES["double_top"]
    quiet = path(waypoints)
    loud = path(waypoints, volume_at={breakout: 400_000})
    strict = {**params, "volume_confirm": True, "volume_mult": 2.0}
    assert detect("double_top", quiet, strict) == []
    (e,) = detect("double_top", loud, strict)
    assert e.metadata["volume_ratio"] == pytest.approx(4.0)
    assert e.confidence > detect("double_top", quiet, params)[0].confidence


def test_atr_tolerance() -> None:
    _waypoints, params, _, _ = CASES["double_top"]
    bars = path([(0, 100), (30, 130), (45, 115), (60, 133), (85, 100)])  # peaks 2.3% apart
    assert detect("double_top", bars, params) == []
    assert detect("double_top", bars, {**params, "tolerance_atr": 3.0})


def test_trendline_r2_threshold() -> None:
    three = {**PIVOTS_3, "min_touches": 3}  # 3 pivots per line, so R^2 applies to both
    good, *_ = CASES["symmetrical_triangle"]
    assert detect("symmetrical_triangle", path(good), three)
    # highs 130, 118, 128 do not line up
    bad = [(0, 100), (10, 130), (20, 104), (30, 118), (40, 108), (50, 128), (58, 112), (70, 135)]
    assert detect("symmetrical_triangle", path(bad), three) == []


def test_cup_needs_rounded_bottom() -> None:
    v_shape = [(0, 100), (5, 130), (25, 100), (45, 130), (52, 122), (58, 124), (65, 140)]
    # a straight V: the quadratic fit is weak only if we demand a very round cup
    assert detect("cup_and_handle", path(v_shape), {**PIVOTS_3, "cup_r2_min": 0.99}) == []


def test_flag_retracing_too_much_is_not_a_flag() -> None:
    bars = path([(0, 100), (20, 100), (30, 125), (37, 110), (40, 130)])
    assert detect("bull_flag", bars) == []


def test_support_and_resistance_zones() -> None:
    bars = path(
        [(0, 100), (10, 120), (20, 105), (30, 120), (40, 104), (50, 119.5), (60, 106), (70, 125)]
    )
    events = detect("support_resistance", bars, PIVOTS_3)
    assert [(e.pattern, e.direction) for e in events] == [
        ("resistance_zone", Side.SHORT),
        ("support_zone", Side.LONG),
    ]
    res, sup = events
    assert res.metadata["touches"] == 3
    assert res.level == pytest.approx(np.mean([120, 120, 119.5]) * 1.002, rel=1e-3)
    assert sup.invalidation is not None
    assert sup.invalidation < cast(float, sup.metadata["zone_bottom"])
    for e in events:  # reported when the third touch is confirmed, not before
        third = max(p.timestamp for p in e.points)
        assert e.timestamp > third


def test_every_chart_detector_is_causal_on_random_data() -> None:
    bars = random_bars(900, seed=11)
    chart = [n for n in registry.patterns.names() if registry.patterns.get(n).kind == "chart"]
    assert len(chart) == 20
    total = 0
    for name in chart:
        full = detect(name, bars)
        total += len(full)
        for cut in (250, 600):
            part = detect(name, bars.iloc[:cut])
            assert part == [e for e in full if e.timestamp < bars.index[cut]], name
    assert total > 0


@pytest.mark.parametrize("freq", ["h", "W-FRI", "ME"])
def test_works_on_any_timeframe(freq: str) -> None:
    waypoints, params, direction, breakout = CASES["double_top"]
    bars = path(waypoints, freq=freq)
    (e,) = detect("double_top", bars, params)
    assert e.direction is direction
    assert bars.index.get_loc(e.timestamp) == breakout
