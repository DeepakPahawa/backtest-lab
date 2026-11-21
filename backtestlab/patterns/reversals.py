"""Horizontal-level reversal patterns: double / triple tops and bottoms, head and shoulders.

Each is matched on consecutive alternating pivots and triggers on the first close beyond
the neckline after the last pivot is confirmed (see ``chart_base``). A close beyond the
pattern's extreme (the higher peak, the head) before that invalidates it.

Tops are built with ``sign = +1`` and bottoms with ``sign = -1``: comparisons are made on
``sign * price`` so one implementation serves both.
"""

from __future__ import annotations

import math
from typing import ClassVar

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
    closeness,
    kinds,
)
from backtestlab.patterns.pivots import Pivot


def _bounds(sign: int, extreme: Line, neckline: Line) -> tuple[Line, Line, tuple[BreakSide]]:
    """(upper, lower, accepted breakout side) for a top (+1) or bottom (-1)."""
    if sign > 0:
        return extreme, neckline, ("down",)
    return neckline, extreme, ("up",)


class _Multiple(ChartDetector):
    """Double (``peaks = 2``) or triple (``peaks = 3``) top/bottom."""

    sign: ClassVar[int] = 1
    peaks: ClassVar[int] = 2
    pattern_name: ClassVar[str] = ""

    def windows(self) -> tuple[int, ...]:
        return (2 * self.peaks - 1,)

    def build(self, f: Frame, pivots: tuple[Pivot, ...]) -> Setup | None:
        sig = "HL" * (self.peaks - 1) + "H" if self.sign > 0 else "LH" * (self.peaks - 1) + "L"
        if kinds(pivots) != sig:
            return None
        s = self.sign
        peaks, troughs = list(pivots[::2]), list(pivots[1::2])
        prices = [pv.price for pv in peaks]
        hi, lo = max(prices), min(prices)
        mean = sum(prices) / len(prices)
        last = pivots[-1].index
        tol = f.tol(mean, last)
        if hi - lo > tol:
            return None
        neck = min(t.price for t in troughs) if s > 0 else max(t.price for t in troughs)
        depth = s * (mean - neck)
        if depth < 2 * tol:
            return None  # the valley between the peaks is too shallow
        extreme = Line.flat(hi if s > 0 else lo)
        neckline = Line.flat(neck)
        upper, lower, accept = _bounds(s, extreme, neckline)
        word = "peak" if s > 0 else "trough"
        labels = [f"{word}{k + 1}" for k in range(self.peaks)]
        between = ["neck"] if self.peaks == 2 else ["neck1", "neck2"]
        named: list[tuple[str, Pivot]] = []
        for k, pv in enumerate(pivots):
            named.append((labels[k // 2] if k % 2 == 0 else between[k // 2], pv))
        return Setup(
            pattern=self.pattern_name,
            pivots=named,
            upper=upper,
            lower=lower,
            accept=accept,
            height=depth,
            lines=[
                ("neckline", neckline, troughs[0].index),
                ("resistance" if s > 0 else "support", extreme, peaks[0].index),
            ],
            scores={
                "match": closeness(hi, lo, tol),
                "depth": clip01(depth / (6 * tol)),
            },
        )


@register_pattern("double_top")
class DoubleTop(_Multiple):
    """Double Top: two matching peaks; bearish on a close below the valley between them."""

    patterns = ("double_top",)
    pattern_name = "double_top"


@register_pattern("double_bottom")
class DoubleBottom(_Multiple):
    """Double Bottom: two matching troughs; bullish on a close above the peak between them."""

    patterns = ("double_bottom",)
    pattern_name = "double_bottom"
    sign = -1


@register_pattern("triple_top")
class TripleTop(_Multiple):
    """Triple Top: three matching peaks; bearish on a close below the lower valley."""

    patterns = ("triple_top",)
    pattern_name = "triple_top"
    peaks = 3


@register_pattern("triple_bottom")
class TripleBottom(_Multiple):
    """Triple Bottom: three matching troughs; bullish on a close above the higher peak."""

    patterns = ("triple_bottom",)
    pattern_name = "triple_bottom"
    peaks = 3
    sign = -1


# --------------------------------------------------------------------------- head & shoulders


class HeadShouldersParams(ChartParams):
    shoulder_tolerance_mult: float = Field(
        default=2.0, gt=0, description="Shoulders must match within this many tolerances"
    )
    head_margin_mult: float = Field(
        default=1.0, ge=0, description="Head must clear the higher shoulder by this many tols"
    )


class _HeadShoulders(ChartDetector):
    params_model = HeadShouldersParams
    sign: ClassVar[int] = 1
    pattern_name: ClassVar[str] = ""
    window = 5

    def build(self, f: Frame, pivots: tuple[Pivot, ...]) -> Setup | None:
        s = self.sign
        if kinds(pivots) != ("HLHLH" if s > 0 else "LHLHL"):
            return None
        p = self.params
        assert isinstance(p, HeadShouldersParams)
        ls, n1, head, n2, rs = pivots
        tol = f.tol((ls.price + rs.price) / 2, rs.index)
        if abs(ls.price - rs.price) > p.shoulder_tolerance_mult * tol:
            return None
        if s * head.price < max(s * ls.price, s * rs.price) + p.head_margin_mult * tol:
            return None
        neckline = Line.through(n1.index, n1.price, n2.index, n2.price)
        # both shoulders must sit clearly beyond the neckline
        for sh in (ls, rs):
            if s * (sh.price - neckline.at(sh.index)) < tol:
                return None
        height = s * (head.price - neckline.at(head.index))
        extreme = Line.flat(head.price)
        upper, lower, accept = _bounds(s, extreme, neckline)
        side = accept[0]
        left, right = head.index - ls.index, rs.index - head.index
        symmetry = clip01(1.0 - abs(math.log(right / left)) / math.log(3.0)) if left > 0 else 0.0
        return Setup(
            pattern=self.pattern_name,
            pivots=[
                ("left_shoulder", ls),
                ("neck1", n1),
                ("head", head),
                ("neck2", n2),
                ("right_shoulder", rs),
            ],
            upper=upper,
            lower=lower,
            accept=accept,
            height=height,
            lines=[("neckline", neckline, n1.index)],
            scores={
                "shoulders": closeness(ls.price, rs.price, p.shoulder_tolerance_mult * tol),
                "symmetry": symmetry,
                "head": clip01(
                    (s * head.price - max(s * ls.price, s * rs.price)) / max(height, 1e-9) * 2
                ),
            },
            stop={side: lambda _j: rs.price},  # conventional stop beyond the right shoulder
            target={side: lambda j: neckline.at(j) - s * height},
        )


@register_pattern("head_and_shoulders")
class HeadAndShoulders(_HeadShoulders):
    """Head & Shoulders: higher head between matching shoulders; bearish below the neckline."""

    patterns = ("head_and_shoulders",)
    pattern_name = "head_and_shoulders"


@register_pattern("inverse_head_and_shoulders")
class InverseHeadAndShoulders(_HeadShoulders):
    """Inverse Head & Shoulders: lower head between matching shoulders; bullish above it."""

    patterns = ("inverse_head_and_shoulders",)
    pattern_name = "inverse_head_and_shoulders"
    sign = -1
