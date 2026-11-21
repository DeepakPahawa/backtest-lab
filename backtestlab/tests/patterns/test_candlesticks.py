from __future__ import annotations

from typing import Any

import pytest

from backtestlab.core import registry
from backtestlab.core.enums import Side
from backtestlab.core.interfaces import PatternEvent
from backtestlab.tests.patterns.synth import candles

Candle = tuple[float, float, float, float]
DOWN, UP = -1.0, 1.0

LONG_RED: Candle = (104, 104.2, 99.8, 100)
LONG_GREEN: Candle = (100, 104.2, 99.8, 104)
HAMMER: Candle = (100, 100.3, 96, 100.2)
INVERTED: Candle = (100, 104, 99.9, 100.2)

# name -> (candles, prior trend per bar, expected direction)
CASES: dict[str, tuple[list[Candle], float, Side | None]] = {
    "doji": ([(100, 101, 99, 100.05)], DOWN, None),
    "hammer": ([HAMMER], DOWN, Side.LONG),
    "hanging_man": ([HAMMER], UP, Side.SHORT),
    "inverted_hammer": ([INVERTED], DOWN, Side.LONG),
    "shooting_star": ([INVERTED], UP, Side.SHORT),
    "bullish_engulfing": ([(101, 101.5, 99.5, 100), (99.8, 102.5, 99.5, 102)], DOWN, Side.LONG),
    "bearish_engulfing": ([(100, 101.5, 99.5, 101), (101.2, 101.5, 99, 99.5)], UP, Side.SHORT),
    "bullish_harami": ([LONG_RED, (101, 102.5, 100.5, 102)], DOWN, Side.LONG),
    "bearish_harami": ([LONG_GREEN, (103, 103.5, 101.5, 102)], UP, Side.SHORT),
    "piercing_line": ([LONG_RED, (99.5, 103, 99, 102.5)], DOWN, Side.LONG),
    "dark_cloud_cover": ([LONG_GREEN, (104.5, 105, 101, 101.5)], UP, Side.SHORT),
    "morning_star": (
        [LONG_RED, (99.8, 100.2, 99.2, 99.6), (100, 103.5, 99.8, 103)],
        DOWN,
        Side.LONG,
    ),
    "evening_star": (
        [LONG_GREEN, (104.2, 104.8, 103.9, 104.4), (104, 104.1, 100.5, 101)],
        UP,
        Side.SHORT,
    ),
    "three_white_soldiers": (
        [(100, 102.1, 99.9, 102), (101, 104.1, 100.9, 104), (103, 106.1, 102.9, 106)],
        DOWN,
        Side.LONG,
    ),
    "three_black_crows": (
        [(106, 106.1, 103.9, 104), (105, 105.1, 101.9, 102), (103, 103.1, 99.9, 100)],
        UP,
        Side.SHORT,
    ),
}


def detect(name: str, rows: list[Candle], trend: float, **params: Any) -> list[PatternEvent]:
    bars = candles(rows, lead=12, lead_trend=trend)
    events = registry.patterns.create(name, params).detect(bars)
    return [e for e in events if e.timestamp == bars.index[-1]]


def test_every_candlestick_pattern_is_covered() -> None:
    names = {n for n in registry.patterns.names() if registry.patterns.get(n).kind == "candlestick"}
    assert names == set(CASES)


@pytest.mark.parametrize("name", sorted(CASES))
def test_detects_textbook_candles(name: str) -> None:
    rows, trend, direction = CASES[name]
    (e,) = detect(name, rows, trend)
    assert e.pattern == name
    assert e.direction is direction
    bars = candles(rows, lead=12, lead_trend=trend)
    assert e.start == bars.index[-len(rows)]
    assert len(e.points) == len(rows)
    if direction is Side.LONG:
        assert e.invalidation == min(r[2] for r in rows)
        assert e.target is not None
        assert e.target > rows[-1][3]
    elif direction is Side.SHORT:
        assert e.invalidation == max(r[1] for r in rows)
        assert e.target is not None
        assert e.target < rows[-1][3]
    else:
        assert e.target is None
        assert e.invalidation is None


def test_hammer_shape_depends_on_trend() -> None:
    assert detect("hammer", [HAMMER], UP) == []
    assert detect("hanging_man", [HAMMER], DOWN) == []
    assert detect("shooting_star", [INVERTED], DOWN) == []
    assert detect("inverted_hammer", [INVERTED], UP) == []


def test_optional_trend_filter() -> None:
    rows = CASES["bullish_engulfing"][0]
    assert detect("bullish_engulfing", rows, UP)  # no filter: shape alone
    assert detect("bullish_engulfing", rows, UP, trend_filter=True) == []
    assert detect("bullish_engulfing", rows, DOWN, trend_filter=True)


def test_negatives() -> None:
    assert detect("doji", [(100, 102, 98, 101.5)], DOWN) == []
    # engulfing needs the whole prior body covered
    assert (
        detect("bullish_engulfing", [(101, 101.5, 99.5, 100), (99.8, 102, 99.5, 100.5)], DOWN) == []
    )
    # piercing must close above the midpoint of the first body
    assert detect("piercing_line", [LONG_RED, (99.5, 103, 99, 101)], DOWN) == []
    # soldiers must each close higher
    soldiers: list[Candle] = [
        (100, 102.1, 99.9, 102),
        (101, 104.1, 100.9, 104),
        (103, 104.6, 102.9, 103.9),
    ]
    assert detect("three_white_soldiers", soldiers, DOWN) == []
