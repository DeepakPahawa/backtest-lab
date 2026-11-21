"""Shared machinery for chart-pattern detectors.

A chart detector turns the pivot sequence into **setups**: a candidate formation with an upper
and a lower boundary (horizontal levels or trendlines). Starting at the bar where the setup's
last pivot is confirmed, the engine walks forward bar by bar:

* a close above ``upper`` or below ``lower`` on a side the setup accepts is the **breakout**
  (the pattern triggers on that bar);
* a close beyond a side it does not accept invalidates the setup;
* no breakout within ``max_breakout_bars`` (or before a triangle's apex) drops it.

So an event's ``timestamp`` is always the breakout bar, and every input (pivots, ATR, average
volume) was known at that bar's close. With ``volume_confirm`` the breakout bar's volume must
also be at least ``volume_mult`` x the average of the previous ``volume_length`` bars.

Tolerances: two prices "match" when they are within ``tolerance_pct`` % of their mean, or
within ``tolerance_atr`` x ATR when that is set.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.enums import Side
from backtestlab.core.interfaces import (
    KeyPoint,
    Params,
    PatternDetector,
    PatternEvent,
    PatternKind,
    TrendLine,
)
from backtestlab.patterns.pivots import Pivot, PivotParams, find_pivots, true_range_atr

BreakSide = Literal["up", "down"]


class ChartParams(Params):
    pivot_method: Literal["zigzag", "fractal"] = Field(default="zigzag", description="Pivots")
    pivot_depth: int = Field(default=3, ge=1, description="Pivot confirmation depth (bars)")
    pivot_threshold_pct: float = Field(default=5.0, gt=0, description="Zigzag reversal %")
    pivot_threshold_atr: float | None = Field(
        default=None, gt=0, description="Zigzag reversal in ATRs (overrides %)"
    )
    tolerance_pct: float = Field(default=2.0, gt=0, description="Price match tolerance, %")
    tolerance_atr: float | None = Field(
        default=None, gt=0, description="Price match tolerance in ATRs (overrides %)"
    )
    atr_length: int = Field(default=14, ge=1, description="ATR length")
    min_bars: int = Field(default=10, ge=2, description="Minimum formation length (bars)")
    max_bars: int = Field(default=250, ge=2, description="Maximum formation length (bars)")
    max_breakout_bars: int = Field(
        default=40, ge=1, description="Bars after the last pivot to wait for the breakout"
    )
    r2_min: float = Field(default=0.8, ge=0, le=1, description="Trendline fit R^2 threshold")
    volume_confirm: bool = Field(default=False, description="Require breakout volume")
    volume_mult: float = Field(default=1.5, gt=0, description="Breakout volume vs average")
    volume_length: int = Field(default=20, ge=1, description="Volume average length")

    def pivot_params(self) -> PivotParams:
        return PivotParams(
            method=self.pivot_method,
            depth=self.pivot_depth,
            threshold_pct=self.pivot_threshold_pct,
            threshold_atr=self.pivot_threshold_atr,
            atr_length=self.atr_length,
        )


# --------------------------------------------------------------------------- data


@dataclass
class Frame:
    """Bars as arrays plus the causal helpers every detector needs."""

    bars: pd.DataFrame
    params: ChartParams
    open: np.ndarray = field(init=False)
    high: np.ndarray = field(init=False)
    low: np.ndarray = field(init=False)
    close: np.ndarray = field(init=False)
    volume: np.ndarray = field(init=False)
    index: pd.DatetimeIndex = field(init=False)
    atr: np.ndarray = field(init=False)
    avg_volume: np.ndarray = field(init=False)
    """Mean volume of the ``volume_length`` bars BEFORE each bar (NaN until available)."""

    def __post_init__(self) -> None:
        b = self.bars
        self.open, self.high, self.low, self.close = (
            b[c].to_numpy(dtype=float) for c in ("open", "high", "low", "close")
        )
        vol = b["volume"] if "volume" in b else pd.Series(np.nan, index=b.index)
        self.volume = vol.to_numpy(dtype=float)
        self.index = pd.DatetimeIndex(b.index)
        self.atr = true_range_atr(b, self.params.atr_length)
        n = self.params.volume_length
        self.avg_volume = (
            pd.Series(self.volume).rolling(n, min_periods=n).mean().shift(1).to_numpy()
        )

    def __len__(self) -> int:
        return len(self.close)

    def tol(self, price: float, i: int) -> float:
        """Absolute price tolerance around ``price`` at bar ``i``."""
        p = self.params
        if p.tolerance_atr is not None:
            a = self.atr[min(i, len(self.atr) - 1)]
            if np.isfinite(a):
                return float(p.tolerance_atr * a)
        return abs(price) * p.tolerance_pct / 100.0

    def matches(self, a: float, b: float, i: int) -> bool:
        return abs(a - b) <= self.tol((a + b) / 2.0, i)

    def volume_ratio(self, j: int) -> float | None:
        avg = self.avg_volume[j]
        if not np.isfinite(avg) or avg <= 0 or not np.isfinite(self.volume[j]):
            return None
        return float(self.volume[j] / avg)

    def ts(self, i: int) -> pd.Timestamp:
        return self.index[i]


# --------------------------------------------------------------------------- lines


@dataclass(frozen=True, slots=True)
class Line:
    """``price = intercept + slope * bar_position``."""

    intercept: float
    slope: float
    r2: float = 1.0
    rms: float = 0.0

    def at(self, i: float) -> float:
        return self.intercept + self.slope * i

    @classmethod
    def flat(cls, price: float) -> Line:
        return cls(price, 0.0)

    @classmethod
    def through(cls, i0: int, p0: float, i1: int, p1: float) -> Line:
        slope = (p1 - p0) / (i1 - i0) if i1 != i0 else 0.0
        return cls(p0 - slope * i0, slope)

    @classmethod
    def fit(cls, xs: Iterable[float], ys: Iterable[float]) -> Line:
        """Least-squares line with its R^2 and RMS residual."""
        x = np.asarray(list(xs), dtype=float)
        y = np.asarray(list(ys), dtype=float)
        if len(x) < 2:
            raise ValueError("need at least two points to fit a line")
        slope, intercept = np.polyfit(x, y, 1)
        resid = y - (intercept + slope * x)
        ss_res = float((resid**2).sum())
        ss_tot = float(((y - y.mean()) ** 2).sum())
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
        return cls(float(intercept), float(slope), r2, float(np.sqrt(ss_res / len(x))))


def fit_ok(line: Line, n_points: int, tol: float, r2_min: float) -> bool:
    """A trendline through pivots is good if R^2 clears the bar, or (for nearly flat lines,
    where R^2 is meaningless) the residuals are well inside the price tolerance."""
    if n_points < 3:
        return True
    return line.r2 >= r2_min or line.rms <= tol / 2.0


# --------------------------------------------------------------------------- setups


StopRule = Callable[[int], float]


@dataclass
class Setup:
    """A formation waiting for its breakout."""

    pattern: str
    pivots: list[tuple[str, Pivot]]
    upper: Line
    lower: Line
    accept: tuple[BreakSide, ...]
    height: float
    """Measured move added to (or subtracted from) the breakout level for the target."""
    lines: list[tuple[str, Line, int]] = field(default_factory=list)
    """(label, line, first bar) drawn from that bar to the breakout."""
    scores: dict[str, float] = field(default_factory=dict)
    """Confidence components in [0, 1]."""
    stop: dict[BreakSide, StopRule] = field(default_factory=dict)
    """Invalidation price per breakout side; default: the opposite boundary at the breakout."""
    target: dict[BreakSide, StopRule] = field(default_factory=dict)
    """Target per breakout side; default: level +/- ``height``."""
    earliest: int = 0
    """No breakout before this bar (e.g. a cup's handle needs time to form)."""
    deadline: int | None = None
    """No breakout after this bar (e.g. a triangle's apex)."""
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def first(self) -> Pivot:
        return self.pivots[0][1]

    @property
    def last(self) -> Pivot:
        return self.pivots[-1][1]


def clip01(x: float) -> float:
    return float(min(1.0, max(0.0, x)))


def closeness(a: float, b: float, tol: float) -> float:
    """1 when a == b, 0 at the tolerance edge."""
    return clip01(1.0 - abs(a - b) / tol) if tol > 0 else 0.0


class ChartDetector(PatternDetector[ChartParams]):
    """Base for pivot-based chart patterns; subclasses yield :class:`Setup` s."""

    kind: ClassVar[PatternKind] = "chart"
    params_model = ChartParams
    window: ClassVar[int] = 5
    """Pivots each candidate formation uses (the engine tries the last ``window`` pivots)."""

    def setups(self, frame: Frame, pivots: tuple[Pivot, ...]) -> Iterable[Setup]:
        """Candidate formations ending at ``pivots[-1]`` (just confirmed). Default: one per
        window size in :meth:`windows`, built by :meth:`build`."""
        for k in self.windows():
            if len(pivots) >= k:
                s = self.build(frame, pivots[-k:])
                if s is not None:
                    yield s

    def windows(self) -> tuple[int, ...]:
        return (self.window,)

    def build(self, frame: Frame, pivots: tuple[Pivot, ...]) -> Setup | None:
        raise NotImplementedError

    def warmup_bars(self) -> int:
        return self.params.atr_length

    # ---------------------------------------------------------------- engine

    def detect(self, bars: pd.DataFrame) -> list[PatternEvent]:
        if len(bars) < 3:
            return []
        frame = Frame(bars, self.params)
        from backtestlab.patterns.pivots import iter_snapshots

        events: list[PatternEvent] = []
        last_trigger: dict[str, int] = {}
        pivots = find_pivots(bars, self.params.pivot_params())
        for snap in iter_snapshots(pivots):
            for setup in self.setups(frame, snap):
                if not self._length_ok(setup):
                    continue
                if setup.first.index <= last_trigger.get(setup.pattern, -1):
                    continue  # overlaps a pattern that already triggered
                ev = self._breakout(frame, setup)
                if ev is not None:
                    events.append(ev)
                    last_trigger[setup.pattern] = int(
                        frame.index.searchsorted(pd.Timestamp(ev.timestamp))
                    )
                    break  # one pattern per newly confirmed pivot
        events.sort(key=lambda e: e.timestamp)
        return events

    def _length_ok(self, s: Setup) -> bool:
        length = s.last.index - s.first.index
        return self.params.min_bars <= length <= self.params.max_bars

    def _breakout(self, f: Frame, s: Setup) -> PatternEvent | None:
        p = self.params
        start = max(s.last.confirmed_index, s.last.index + 1, s.earliest)
        stop = min(len(f) - 1, s.last.index + p.max_breakout_bars)
        if s.deadline is not None:
            stop = min(stop, s.deadline)
        for j in range(start, stop + 1):
            c = f.close[j]
            side: BreakSide | None = None
            if c > s.upper.at(j):
                side = "up"
            elif c < s.lower.at(j):
                side = "down"
            if side is None:
                continue
            if side not in s.accept:
                return None  # closed beyond the wrong side: invalidated
            vol = f.volume_ratio(j)
            if p.volume_confirm and (vol is None or vol < p.volume_mult):
                return None
            return self._event(f, s, j, side, vol)
        return None

    def _event(
        self, f: Frame, s: Setup, j: int, side: BreakSide, vol: float | None
    ) -> PatternEvent:
        p = self.params
        level = s.upper.at(j) if side == "up" else s.lower.at(j)
        sign = 1.0 if side == "up" else -1.0
        target = s.target[side](j) if side in s.target else level + sign * s.height
        if side in s.stop:
            invalidation = s.stop[side](j)
        else:
            invalidation = s.lower.at(j) if side == "up" else s.upper.at(j)
        scores = dict(s.scores)
        if vol is not None:
            scores["volume"] = clip01((vol - 1.0) / max(p.volume_mult - 1.0, 1e-9))
        confidence = float(np.mean(list(scores.values()))) if scores else 0.5
        lines = tuple(
            TrendLine(
                label=label,
                start=f.ts(i0).to_pydatetime(),
                start_price=round(line.at(i0), 4),
                end=f.ts(j).to_pydatetime(),
                end_price=round(line.at(j), 4),
            )
            for label, line, i0 in s.lines
        )
        meta: dict[str, Any] = {
            "breakout": side,
            "volume_ratio": None if vol is None else round(vol, 3),
            "scores": {k: round(v, 3) for k, v in scores.items()},
            "height": round(s.height, 4),
        }
        meta.update(s.metadata)
        return PatternEvent(
            pattern=s.pattern,
            timestamp=f.ts(j).to_pydatetime(),
            start=s.first.timestamp.to_pydatetime(),
            end=s.last.timestamp.to_pydatetime(),
            direction=Side.LONG if side == "up" else Side.SHORT,
            confidence=round(clip01(confidence), 4),
            points=tuple(
                KeyPoint(label=label, timestamp=pv.timestamp.to_pydatetime(), price=pv.price)
                for label, pv in s.pivots
            ),
            lines=lines,
            level=round(float(level), 4),
            target=round(float(target), 4),
            invalidation=round(float(invalidation), 4),
            metadata=meta,
        )


def kinds(pivots: Iterable[Pivot]) -> str:
    """``"HLH"``-style signature of a pivot window."""
    return "".join("H" if pv.is_high else "L" for pv in pivots)


def closes_inside(f: Frame, i0: int, i1: int, upper: Line, lower: Line, *, slack: float) -> float:
    """Share of closes in ``[i0, i1]`` within the boundaries (+/- ``slack``)."""
    if i1 < i0:
        return 1.0
    xs = np.arange(i0, i1 + 1)
    c = f.close[i0 : i1 + 1]
    ok = (c <= upper.intercept + upper.slope * xs + slack) & (
        c >= lower.intercept + lower.slope * xs - slack
    )
    return float(ok.mean())


__all__ = [
    "BreakSide",
    "ChartDetector",
    "ChartParams",
    "Frame",
    "Line",
    "Setup",
    "clip01",
    "closeness",
    "closes_inside",
    "fit_ok",
    "kinds",
]
