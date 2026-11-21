"""Two-trendline patterns: triangles, wedges, rectangles and channels.

The last 4-6 alternating pivots are split into highs and lows and a least-squares line is
fitted through each. A line with 3+ pivots must reach ``r2_min`` (or, when nearly flat, keep
its residuals within half the tolerance). At least ``min_inside`` of the closes in the
formation must lie between the lines (+/- tolerance).

Each line's change over the formation is classed as flat (within the tolerance), rising or
falling; the width at the end vs the start as converging (< ``converge_ratio``) or parallel:

======================  ==========  ==========  ===========  =====================
pattern                 upper       lower       width        triggers on
======================  ==========  ==========  ===========  =====================
ascending_triangle      flat        rising      converging   close above (bullish)
descending_triangle     falling     flat        converging   close below (bearish)
symmetrical_triangle    falling     rising      converging   either side
rising_wedge            rising      rising      converging   close below (bearish)
falling_wedge           falling     falling     converging   close above (bullish)
rectangle               flat        flat        parallel     either side
channel_up              rising      rising      parallel     either side
channel_down            falling     falling     parallel     either side
======================  ==========  ==========  ===========  =====================

A close beyond the "wrong" side invalidates single-direction patterns. Converging patterns
must break out before the apex. Target: the formation's widest height projected from the
breakout (channels and rectangles use their current width).
"""

from __future__ import annotations

import math
from typing import ClassVar, Literal

from pydantic import Field

from backtestlab.core.registry import register_pattern
from backtestlab.patterns.chart_base import (
    BreakSide,
    ChartDetector,
    ChartParams,
    Frame,
    Line,
    Setup,
    clip01,
    closes_inside,
    fit_ok,
)
from backtestlab.patterns.pivots import Pivot

Slope = Literal["flat", "rising", "falling"]

_TABLE: dict[tuple[Slope, Slope, bool], tuple[str, tuple[BreakSide, ...]]] = {
    ("flat", "rising", True): ("ascending_triangle", ("up",)),
    ("falling", "flat", True): ("descending_triangle", ("down",)),
    ("falling", "rising", True): ("symmetrical_triangle", ("up", "down")),
    ("rising", "rising", True): ("rising_wedge", ("down",)),
    ("falling", "falling", True): ("falling_wedge", ("up",)),
    ("flat", "flat", False): ("rectangle", ("up", "down")),
    ("rising", "rising", False): ("channel_up", ("up", "down")),
    ("falling", "falling", False): ("channel_down", ("up", "down")),
}


class TrendlineParams(ChartParams):
    converge_ratio: float = Field(
        default=0.75, gt=0, lt=1, description="End/start width below this = converging"
    )
    min_inside: float = Field(
        default=0.9, ge=0, le=1, description="Share of closes that must lie between the lines"
    )
    min_touches: int = Field(default=2, ge=2, description="Pivots required on each line")


def _slope(change: float, tol: float) -> Slope:
    if abs(change) <= tol:
        return "flat"
    return "rising" if change > 0 else "falling"


def classify(  # noqa: PLR0911 - one early exit per failed check
    f: Frame, pivots: tuple[Pivot, ...], p: TrendlineParams
) -> tuple[str, Setup] | None:
    """Fit both lines through ``pivots`` and name the formation, or ``None``."""
    highs = [pv for pv in pivots if pv.is_high]
    lows = [pv for pv in pivots if not pv.is_high]
    if len(highs) < p.min_touches or len(lows) < p.min_touches:
        return None
    i0, i1 = pivots[0].index, pivots[-1].index
    length = i1 - i0
    if length <= 0:
        return None
    upper = Line.fit([pv.index for pv in highs], [pv.price for pv in highs])
    lower = Line.fit([pv.index for pv in lows], [pv.price for pv in lows])
    mid = (upper.at(i1) + lower.at(i1)) / 2
    tol = f.tol(mid, i1)
    if not (fit_ok(upper, len(highs), tol, p.r2_min) and fit_ok(lower, len(lows), tol, p.r2_min)):
        return None
    w0, w1 = upper.at(i0) - lower.at(i0), upper.at(i1) - lower.at(i1)
    if w0 <= tol or w1 <= 0:
        return None
    ratio = w1 / w0
    converging = ratio < p.converge_ratio
    if not converging and not (p.converge_ratio <= ratio <= 1.0 / p.converge_ratio):
        return None  # widening: a broadening formation, not handled
    key = (_slope(upper.slope * length, tol), _slope(lower.slope * length, tol), converging)
    hit = _TABLE.get(key)
    if hit is None:
        return None
    name, accept = hit
    inside = closes_inside(f, i0, i1, upper, lower, slack=tol)
    if inside < p.min_inside:
        return None
    deadline = None
    if converging and upper.slope != lower.slope:
        apex = (lower.intercept - upper.intercept) / (upper.slope - lower.slope)
        if apex <= i1:
            return None
        deadline = math.floor(apex)
    fits = [ln.r2 for ln, n in ((upper, len(highs)), (lower, len(lows))) if n >= 3]
    touches = min(len(highs), len(lows))
    setup = Setup(
        pattern=name,
        pivots=[(f"{'high' if pv.is_high else 'low'}{k + 1}", pv) for k, pv in enumerate(pivots)],
        upper=upper,
        lower=lower,
        accept=accept,
        height=w0 if converging else w1,
        lines=[("upper", upper, highs[0].index), ("lower", lower, lows[0].index)],
        scores={
            "fit": clip01(sum(fits) / len(fits)) if fits else 0.6,
            "inside": inside,
            "touches": clip01(touches / 3.0),
        },
        deadline=deadline,
        metadata={"width_ratio": round(ratio, 3)},
    )
    return name, setup


class _Trendline(ChartDetector):
    params_model = TrendlineParams
    pattern_name: ClassVar[str] = ""

    def windows(self) -> tuple[int, ...]:
        return (6, 5, 4)

    def build(self, f: Frame, pivots: tuple[Pivot, ...]) -> Setup | None:
        assert isinstance(self.params, TrendlineParams)
        hit = classify(f, pivots, self.params)
        if hit is None or hit[0] != self.pattern_name:
            return None
        return hit[1]


def _make(name: str, doc: str) -> type[_Trendline]:
    cls = type(
        "".join(w.title() for w in name.split("_")),
        (_Trendline,),
        {"__doc__": doc, "pattern_name": name, "patterns": (name,), "__module__": __name__},
    )
    register_pattern(name)(cls)
    return cls


AscendingTriangle = _make(
    "ascending_triangle", "Ascending Triangle: flat highs, rising lows; bullish breakout."
)
DescendingTriangle = _make(
    "descending_triangle", "Descending Triangle: falling highs, flat lows; bearish breakdown."
)
SymmetricalTriangle = _make(
    "symmetrical_triangle", "Symmetrical Triangle: converging highs and lows; either side."
)
RisingWedge = _make("rising_wedge", "Rising Wedge: rising, converging lines; bearish breakdown.")
FallingWedge = _make("falling_wedge", "Falling Wedge: falling, converging lines; bullish breakout.")
Rectangle = _make("rectangle", "Rectangle / Range: flat parallel highs and lows; either side.")
ChannelUp = _make("channel_up", "Up Channel: rising parallel lines; breakout on either side.")
ChannelDown = _make(
    "channel_down", "Down Channel: falling parallel lines; breakout on either side."
)
