"""Candlestick patterns (1-3 bars), reported on the close of their last candle.

Terms: ``body = |close - open|``, ``range = high - low``, upper / lower shadow = the wick above
/ below the body. A "long" candle has ``body >= long_body * range``.

Trend context compares the close just before the pattern with the close ``trend_length`` bars
earlier (only bars before the pattern are used). Hammer / hanging man and inverted hammer /
shooting star have the same shape and differ only by trend, so they always require it. For
every other pattern it is optional (``trend_filter``): bullish patterns then need a prior
downtrend and bearish ones a prior uptrend.

For pattern statistics the invalidation is the pattern's low (bullish) / high (bearish) and
the target ``target_r`` times that risk from the close. Doji is neutral and has neither.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar, Literal

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.enums import Side
from backtestlab.core.interfaces import KeyPoint, Params, PatternDetector, PatternEvent
from backtestlab.core.registry import register_pattern

Trend = Literal["up", "down"]


class CandleParams(Params):
    trend_filter: bool = Field(default=False, description="Require the prior trend")
    trend_length: int = Field(default=10, ge=1, description="Bars used for the prior trend")
    doji_body: float = Field(default=0.1, gt=0, lt=1, description="Doji: body <= this * range")
    long_body: float = Field(default=0.5, gt=0, lt=1, description="Long candle: body >= this")
    shadow_ratio: float = Field(
        default=2.0, gt=0, description="Hammer family: long shadow >= this * body"
    )
    small_shadow: float = Field(
        default=0.15, ge=0, lt=1, description="Hammer family: other shadow <= this * range"
    )
    star_body: float = Field(
        default=0.3, gt=0, lt=1, description="Star: middle body <= this * first body"
    )
    target_r: float = Field(default=2.0, gt=0, description="Statistics target in R")


class Bars:
    """OHLC arrays with the candle measurements the matchers use."""

    def __init__(self, df: pd.DataFrame, p: CandleParams) -> None:
        self.o, self.h, self.l, self.c = (
            df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close")
        )
        self.p = p
        self.body = np.abs(self.c - self.o)
        self.range = self.h - self.l
        self.upper = self.h - np.maximum(self.o, self.c)
        self.lower = np.minimum(self.o, self.c) - self.l
        self.top = np.maximum(self.o, self.c)
        self.bottom = np.minimum(self.o, self.c)

    def bull(self, i: int) -> bool:
        return bool(self.c[i] > self.o[i])

    def bear(self, i: int) -> bool:
        return bool(self.c[i] < self.o[i])

    def long(self, i: int) -> bool:
        return bool(self.range[i] > 0 and self.body[i] >= self.p.long_body * self.range[i])

    def mid(self, i: int) -> float:
        return float((self.o[i] + self.c[i]) / 2)

    def trend(self, k: int) -> Trend | None:
        """Trend into bar ``k`` (inclusive), from closes up to ``k`` only."""
        n = self.p.trend_length
        if k - n < 0:
            return None
        d = self.c[k] - self.c[k - n]
        if d > 0:
            return "up"
        if d < 0:
            return "down"
        return None


Matcher = Callable[[Bars, int], bool]
"""``match(bars, i)``: does the pattern END on bar ``i``?"""


class CandleDetector(PatternDetector[CandleParams]):
    kind = "candlestick"
    params_model = CandleParams
    n_bars: ClassVar[int] = 1
    direction: ClassVar[Side | None] = None
    needs_trend: ClassVar[Trend | None] = None
    """Prior trend the pattern always requires (hammer family)."""

    def match(self, b: Bars, i: int) -> bool:
        raise NotImplementedError

    def warmup_bars(self) -> int:
        return self.n_bars + self.params.trend_length

    def _trend_ok(self, b: Bars, first: int) -> bool:
        want = self.needs_trend
        if want is None and self.params.trend_filter and self.direction is not None:
            want = "down" if self.direction is Side.LONG else "up"
        return want is None or b.trend(first - 1) == want

    def detect(self, bars: pd.DataFrame) -> list[PatternEvent]:
        p = self.params
        b = Bars(bars, p)
        idx = pd.DatetimeIndex(bars.index)
        out: list[PatternEvent] = []
        name = self.patterns[0]
        for i in range(self.n_bars - 1, len(bars)):
            first = i - self.n_bars + 1
            if not self.match(b, i) or not self._trend_ok(b, first):
                continue
            lo, hi = float(b.l[first : i + 1].min()), float(b.h[first : i + 1].max())
            close = float(b.c[i])
            target = invalidation = None
            if self.direction is Side.LONG:
                invalidation, target = lo, close + p.target_r * (close - lo)
            elif self.direction is Side.SHORT:
                invalidation, target = hi, close - p.target_r * (hi - close)
            out.append(
                PatternEvent(
                    pattern=name,
                    timestamp=idx[i].to_pydatetime(),
                    start=idx[first].to_pydatetime(),
                    end=idx[i].to_pydatetime(),
                    direction=self.direction,
                    confidence=1.0,
                    points=tuple(
                        KeyPoint(
                            label=f"candle{k + 1}",
                            timestamp=idx[first + k].to_pydatetime(),
                            price=float(b.c[first + k]),
                        )
                        for k in range(self.n_bars)
                    ),
                    level=close,
                    target=None if target is None else round(target, 4),
                    invalidation=invalidation,
                    metadata={"trend": b.trend(first - 1)},
                )
            )
        return out


def _candle(
    name: str,
    doc: str,
    match: Matcher,
    *,
    n_bars: int = 1,
    direction: Side | None = None,
    needs_trend: Trend | None = None,
) -> type[CandleDetector]:
    def _match(self: CandleDetector, b: Bars, i: int) -> bool:
        return i - n_bars + 1 >= 0 and match(b, i)

    cls = type(
        "".join(w.title() for w in name.split("_")),
        (CandleDetector,),
        {
            "__doc__": doc,
            "__module__": __name__,
            "patterns": (name,),
            "n_bars": n_bars,
            "direction": direction,
            "needs_trend": needs_trend,
            "match": _match,
        },
    )
    register_pattern(name)(cls)
    return cls


# --------------------------------------------------------------------------- shapes


def _doji(b: Bars, i: int) -> bool:
    return bool(b.range[i] > 0 and b.body[i] <= b.p.doji_body * b.range[i])


def _hammer_shape(b: Bars, i: int) -> bool:
    p = b.p
    return bool(
        b.range[i] > 0
        and b.body[i] > 0
        and b.lower[i] >= p.shadow_ratio * b.body[i]
        and b.upper[i] <= p.small_shadow * b.range[i]
    )


def _inverted_shape(b: Bars, i: int) -> bool:
    p = b.p
    return bool(
        b.range[i] > 0
        and b.body[i] > 0
        and b.upper[i] >= p.shadow_ratio * b.body[i]
        and b.lower[i] <= p.small_shadow * b.range[i]
    )


def _bull_engulfing(b: Bars, i: int) -> bool:
    j = i - 1
    return (
        b.bear(j)
        and b.bull(i)
        and b.o[i] <= b.c[j]
        and b.c[i] >= b.o[j]
        and bool(b.body[i] > b.body[j])
    )


def _bear_engulfing(b: Bars, i: int) -> bool:
    j = i - 1
    return (
        b.bull(j)
        and b.bear(i)
        and b.o[i] >= b.c[j]
        and b.c[i] <= b.o[j]
        and bool(b.body[i] > b.body[j])
    )


def _inside_body(b: Bars, i: int) -> bool:
    j = i - 1
    return bool(b.top[i] <= b.top[j] and b.bottom[i] >= b.bottom[j] and b.body[i] < b.body[j])


def _bull_harami(b: Bars, i: int) -> bool:
    return b.bear(i - 1) and b.long(i - 1) and b.bull(i) and _inside_body(b, i)


def _bear_harami(b: Bars, i: int) -> bool:
    return b.bull(i - 1) and b.long(i - 1) and b.bear(i) and _inside_body(b, i)


def _piercing(b: Bars, i: int) -> bool:
    j = i - 1
    return b.bear(j) and b.long(j) and b.bull(i) and b.o[i] < b.c[j] and b.mid(j) < b.c[i] < b.o[j]


def _dark_cloud(b: Bars, i: int) -> bool:
    j = i - 1
    return b.bull(j) and b.long(j) and b.bear(i) and b.o[i] > b.c[j] and b.o[j] < b.c[i] < b.mid(j)


def _morning_star(b: Bars, i: int) -> bool:
    a, m = i - 2, i - 1
    return (
        b.bear(a)
        and b.long(a)
        and bool(b.body[m] <= b.p.star_body * b.body[a])
        and b.top[m] <= b.c[a] + b.body[m]  # the star sits low, at or near the first close
        and b.bull(i)
        and b.c[i] > b.mid(a)
    )


def _evening_star(b: Bars, i: int) -> bool:
    a, m = i - 2, i - 1
    return (
        b.bull(a)
        and b.long(a)
        and bool(b.body[m] <= b.p.star_body * b.body[a])
        and b.bottom[m] >= b.c[a] - b.body[m]
        and b.bear(i)
        and b.c[i] < b.mid(a)
    )


def _soldiers(b: Bars, i: int) -> bool:
    for k in (i - 2, i - 1, i):
        if not (b.bull(k) and b.long(k) and b.upper[k] <= b.body[k] * 0.5):
            return False
    for k in (i - 1, i):
        if not (b.c[k] > b.c[k - 1] and b.bottom[k - 1] <= b.o[k] <= b.top[k - 1]):
            return False
    return True


def _crows(b: Bars, i: int) -> bool:
    for k in (i - 2, i - 1, i):
        if not (b.bear(k) and b.long(k) and b.lower[k] <= b.body[k] * 0.5):
            return False
    for k in (i - 1, i):
        if not (b.c[k] < b.c[k - 1] and b.bottom[k - 1] <= b.o[k] <= b.top[k - 1]):
            return False
    return True


L, S = Side.LONG, Side.SHORT

Doji = _candle("doji", "Doji: open and close almost equal; indecision (neutral).", _doji)
Hammer = _candle(
    "hammer",
    "Hammer: small body on top of a long lower shadow, after a downtrend; bullish.",
    _hammer_shape,
    direction=L,
    needs_trend="down",
)
HangingMan = _candle(
    "hanging_man",
    "Hanging Man: hammer shape after an uptrend; bearish.",
    _hammer_shape,
    direction=S,
    needs_trend="up",
)
InvertedHammer = _candle(
    "inverted_hammer",
    "Inverted Hammer: small body under a long upper shadow, after a downtrend; bullish.",
    _inverted_shape,
    direction=L,
    needs_trend="down",
)
ShootingStar = _candle(
    "shooting_star",
    "Shooting Star: inverted-hammer shape after an uptrend; bearish.",
    _inverted_shape,
    direction=S,
    needs_trend="up",
)
BullishEngulfing = _candle(
    "bullish_engulfing",
    "Bullish Engulfing: an up candle whose body engulfs the prior down body.",
    _bull_engulfing,
    n_bars=2,
    direction=L,
)
BearishEngulfing = _candle(
    "bearish_engulfing",
    "Bearish Engulfing: a down candle whose body engulfs the prior up body.",
    _bear_engulfing,
    n_bars=2,
    direction=S,
)
BullishHarami = _candle(
    "bullish_harami",
    "Bullish Harami: a small up body inside a long prior down body.",
    _bull_harami,
    n_bars=2,
    direction=L,
)
BearishHarami = _candle(
    "bearish_harami",
    "Bearish Harami: a small down body inside a long prior up body.",
    _bear_harami,
    n_bars=2,
    direction=S,
)
PiercingLine = _candle(
    "piercing_line",
    "Piercing Line: opens below a long down candle's close, closes above its midpoint.",
    _piercing,
    n_bars=2,
    direction=L,
)
DarkCloudCover = _candle(
    "dark_cloud_cover",
    "Dark Cloud Cover: opens above a long up candle's close, closes below its midpoint.",
    _dark_cloud,
    n_bars=2,
    direction=S,
)
MorningStar = _candle(
    "morning_star",
    "Morning Star: long down candle, small star, up candle closing into the first body.",
    _morning_star,
    n_bars=3,
    direction=L,
)
EveningStar = _candle(
    "evening_star",
    "Evening Star: long up candle, small star, down candle closing into the first body.",
    _evening_star,
    n_bars=3,
    direction=S,
)
ThreeWhiteSoldiers = _candle(
    "three_white_soldiers",
    "Three White Soldiers: three long up candles, each opening in the prior body.",
    _soldiers,
    n_bars=3,
    direction=L,
)
ThreeBlackCrows = _candle(
    "three_black_crows",
    "Three Black Crows: three long down candles, each opening in the prior body.",
    _crows,
    n_bars=3,
    direction=S,
)
