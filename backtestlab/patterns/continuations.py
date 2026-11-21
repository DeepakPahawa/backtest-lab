"""Continuation patterns: bull/bear flags and pennants, cup and handle.

**Flags and pennants** are bar-based (they are too small for swing pivots). At each bar ``j``
the detector looks back for a *pole top* ``t`` (the highest high of the last
``flag_min_bars``..``flag_max_bars`` bars, not exceeded since) preceded within
``pole_max_bars`` by a *pole start* at least ``pole_min_pct`` % lower. The bars between the
top and ``j`` are the consolidation; lines are fitted through their highs and lows. The
consolidation may not retrace more than ``max_retrace`` of the pole.

* flag: roughly parallel lines (end/start width >= ``pennant_ratio``) drifting against or
  sideways to the pole;
* pennant: converging lines (falling highs, rising lows).

It triggers when bar ``j`` is the first close above the upper line (below the lower one for
bear patterns). Target: the breakout level plus the pole height; stop: the consolidation low.
Everything uses bars up to ``j`` only. Bear patterns are the mirror image.

**Cup and handle** uses pivots: a rim high, a rounded bottom, a matching right rim (a
quadratic fit through the closes must curve upwards with ``cup_r2_min``), then a handle of
``handle_min_bars``..``handle_max_bars`` bars that stays in the upper part of the cup. It
triggers on a close above the right rim; the stop is the handle low.
"""

from __future__ import annotations

from typing import ClassVar, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.interfaces import PatternEvent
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

# --------------------------------------------------------------------------- flags


class FlagParams(ChartParams):
    pole_min_pct: float = Field(default=8.0, gt=0, description="Minimum pole move, %")
    pole_max_bars: int = Field(default=15, ge=1, description="Maximum pole length (bars)")
    flag_min_bars: int = Field(default=4, ge=3, description="Minimum consolidation bars")
    flag_max_bars: int = Field(default=20, ge=3, description="Maximum consolidation bars")
    max_retrace: float = Field(
        default=0.5, gt=0, le=1, description="Max consolidation retracement of the pole"
    )
    pennant_ratio: float = Field(
        default=0.6, gt=0, lt=1, description="End/start width below this = pennant"
    )


FlagShape = Literal["flag", "pennant"]


def _pseudo(f: Frame, i: int, price: float, kind: Literal["high", "low"], j: int) -> Pivot:
    return Pivot(i, f.ts(i), float(price), kind, j, f.ts(j))


class _Flag(ChartDetector):
    params_model = FlagParams
    sign: ClassVar[int] = 1
    shape: ClassVar[FlagShape] = "flag"
    pattern_name: ClassVar[str] = ""

    def warmup_bars(self) -> int:
        p = self.params
        assert isinstance(p, FlagParams)
        return p.pole_max_bars + p.flag_max_bars + 1

    def detect(self, bars: pd.DataFrame) -> list[PatternEvent]:  # noqa: PLR0912, PLR0915
        p = self.params
        assert isinstance(p, FlagParams)
        f = Frame(bars, p)
        s = self.sign
        # work in "bullish space": a bear flag is a bull flag on negated prices
        hi = f.high if s > 0 else -f.low
        lo = f.low if s > 0 else -f.high
        cl = f.close if s > 0 else -f.close
        side: BreakSide = "up" if s > 0 else "down"
        events: list[PatternEvent] = []
        used_tops: set[int] = set()
        last_trigger = -1
        for j in range(p.flag_min_bars + 2, len(f)):
            a, b = max(0, j - 1 - p.flag_max_bars), j - p.flag_min_bars
            if b <= a:
                continue
            t = a + int(np.argmax(hi[a:b]))
            if t in used_tops or t <= last_trigger or hi[t + 1 : j].max() > hi[t]:
                continue
            s0 = max(0, t - p.pole_max_bars)
            if s0 >= t:
                continue
            ps = s0 + int(np.argmin(lo[s0:t]))
            pole = hi[t] - lo[ps]
            base = abs(f.low[ps] if s > 0 else f.high[ps])
            if base <= 0 or pole / base * 100 < p.pole_min_pct:
                continue
            flag_lo = lo[t + 1 : j].min()
            retrace = (hi[t] - flag_lo) / pole
            if retrace > p.max_retrace:
                continue
            xs = np.arange(t + 1, j)
            up = Line.fit(np.r_[t, xs], hi[t:j])
            dn = Line.fit(xs, lo[t + 1 : j])
            w0, w1 = up.at(t + 1) - dn.at(t + 1), up.at(j - 1) - dn.at(j - 1)
            if w0 <= 0 or w1 <= 0:
                continue
            ratio = w1 / w0
            tol = f.tol(hi[t], j)
            if ratio < p.pennant_ratio:
                shape: FlagShape = "pennant"
                if not (up.slope < 0 < dn.slope):
                    continue
            else:
                shape = "flag"
                if up.slope * (j - t) > tol or ratio > 1.0 / p.pennant_ratio:
                    continue  # drifting with the pole, or widening
            if shape != self.shape:
                continue
            if not (cl[j] > up.at(j) and cl[j - 1] <= up.at(j - 1)):
                continue
            vol = f.volume_ratio(j)
            if p.volume_confirm and (vol is None or vol < p.volume_mult):
                continue
            used_tops.add(t)
            last_trigger = j
            events.append(self._flag_event(f, s, side, j, t, ps, up, dn, pole, retrace, vol))
        return events

    def _flag_event(  # noqa: PLR0917 - internal
        self,
        f: Frame,
        s: int,
        side: BreakSide,
        j: int,
        t: int,
        ps: int,
        up: Line,
        dn: Line,
        pole: float,
        retrace: float,
        vol: float | None,
    ) -> PatternEvent:
        p = self.params
        assert isinstance(p, FlagParams)
        real = (lambda ln: ln) if s > 0 else (lambda ln: Line(-ln.intercept, -ln.slope))
        upper, lower = (real(up), real(dn)) if s > 0 else (real(dn), real(up))
        top_kind: Literal["high", "low"] = "high" if s > 0 else "low"
        start_kind: Literal["high", "low"] = "low" if s > 0 else "high"
        top_price = f.high[t] if s > 0 else f.low[t]
        start_price = f.low[ps] if s > 0 else f.high[ps]
        ext = f.low[t + 1 : j].min() if s > 0 else f.high[t + 1 : j].max()
        setup = Setup(
            pattern=self.pattern_name,
            pivots=[
                ("pole_start", _pseudo(f, ps, start_price, start_kind, j)),
                ("pole_top", _pseudo(f, t, top_price, top_kind, j)),
            ],
            upper=upper,
            lower=lower,
            accept=(side,),
            height=pole,
            lines=[("upper", upper, t), ("lower", lower, t + 1)],
            scores={
                "pole": clip01(pole / abs(start_price) * 100 / (2 * p.pole_min_pct)),
                "retrace": clip01(1.0 - retrace / p.max_retrace),
                "fit": clip01((up.r2 + dn.r2) / 2) if self.shape == "flag" else 0.7,
            },
            stop={side: lambda _j: float(ext)},
            metadata={"pole_bars": t - ps, "flag_bars": j - 1 - t},
        )
        return self._event(f, setup, j, side, vol)


@register_pattern("bull_flag")
class BullFlag(_Flag):
    """Bull Flag: sharp rally, then a small parallel pullback; bullish breakout."""

    patterns = ("bull_flag",)
    pattern_name = "bull_flag"


@register_pattern("bear_flag")
class BearFlag(_Flag):
    """Bear Flag: sharp drop, then a small parallel bounce; bearish breakdown."""

    patterns = ("bear_flag",)
    pattern_name = "bear_flag"
    sign = -1


@register_pattern("bull_pennant")
class BullPennant(_Flag):
    """Bull Pennant: sharp rally, then a small converging consolidation; bullish breakout."""

    patterns = ("bull_pennant",)
    pattern_name = "bull_pennant"
    shape = "pennant"


@register_pattern("bear_pennant")
class BearPennant(_Flag):
    """Bear Pennant: sharp drop, then a small converging consolidation; bearish breakdown."""

    patterns = ("bear_pennant",)
    pattern_name = "bear_pennant"
    sign = -1
    shape = "pennant"


# --------------------------------------------------------------------------- cup and handle


class CupParams(ChartParams):
    min_bars: int = Field(default=20, ge=2, description="Minimum cup length (bars)")
    cup_min_depth_pct: float = Field(default=10.0, gt=0, description="Minimum cup depth, %")
    cup_max_depth_pct: float = Field(default=50.0, gt=0, description="Maximum cup depth, %")
    rim_tolerance_mult: float = Field(
        default=2.0, gt=0, description="Rims must match within this many tolerances"
    )
    cup_r2_min: float = Field(
        default=0.5, ge=0, le=1, description="Quadratic fit R^2 for a rounded bottom"
    )
    handle_min_bars: int = Field(default=3, ge=1, description="Minimum handle length (bars)")
    handle_max_bars: int = Field(default=40, ge=1, description="Maximum handle length (bars)")
    max_handle_retrace: float = Field(
        default=0.5, gt=0, lt=1, description="Handle may retrace at most this much of the cup"
    )


@register_pattern("cup_and_handle")
class CupAndHandle(ChartDetector):
    """Cup & Handle: rounded bottom between matching rims, then a shallow handle; bullish."""

    params_model = CupParams
    patterns = ("cup_and_handle",)
    window = 3

    def build(self, f: Frame, pivots: tuple[Pivot, ...]) -> Setup | None:
        p = self.params
        assert isinstance(p, CupParams)
        if kinds(pivots) != "HLH":
            return None
        left, bottom, right = pivots
        tol = f.tol(right.price, right.index) * p.rim_tolerance_mult
        if abs(left.price - right.price) > tol:
            return None
        rim = min(left.price, right.price)
        depth_pct = (rim - bottom.price) / rim * 100
        if not p.cup_min_depth_pct <= depth_pct <= p.cup_max_depth_pct:
            return None
        span = right.index - left.index
        pos = (bottom.index - left.index) / span if span else 0.0
        if not 0.2 <= pos <= 0.8:
            return None  # bottom too close to one rim: lopsided, not a cup
        r2 = _cup_roundness(f.close[left.index : right.index + 1])
        if r2 < p.cup_r2_min:
            return None
        depth = right.price - bottom.price
        floor_ = right.price - p.max_handle_retrace * depth
        lows = f.low

        def handle_low(j: int) -> float:
            return float(lows[right.index + 1 : j + 1].min())

        return Setup(
            pattern="cup_and_handle",
            pivots=[("left_rim", left), ("bottom", bottom), ("right_rim", right)],
            upper=Line.flat(right.price),
            lower=Line.flat(floor_),
            accept=("up",),
            height=right.price - bottom.price,
            lines=[("rim", Line.flat(right.price), left.index)],
            scores={
                "rims": closeness(left.price, right.price, tol),
                "roundness": clip01(r2),
                "symmetry": clip01(1.0 - abs(pos - 0.5) * 2),
            },
            stop={"up": handle_low},
            earliest=right.index + p.handle_min_bars,
            deadline=right.index + p.handle_max_bars,
            metadata={"cup_depth_pct": round(depth_pct, 2), "cup_bars": span},
        )


def _cup_roundness(closes: np.ndarray) -> float:
    """R^2 of a quadratic fit through the cup's closes; 0 unless it curves upwards."""
    if len(closes) < 5:
        return 0.0
    x = np.linspace(-1.0, 1.0, len(closes))
    a, b, c = np.polyfit(x, closes, 2)
    if a <= 0:
        return 0.0
    fitted = a * x**2 + b * x + c
    ss_res = float(((closes - fitted) ** 2).sum())
    ss_tot = float(((closes - closes.mean()) ** 2).sum())
    return 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
