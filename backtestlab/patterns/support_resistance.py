"""Support and resistance zones from clustered pivots.

Pivots are processed in the order they are confirmed. Each one joins the active zone whose
centre is within tolerance (``tolerance_pct`` / ``tolerance_atr``), or starts a new zone.
Pivots older than ``lookback_bars`` drop out of their zone. When a zone collects
``min_touches`` pivots it is reported, once, on the bar that confirmed the last touch:

* ``support_zone`` (bullish) when that bar closes at or above the zone centre,
* ``resistance_zone`` (bearish) when it closes below.

``level`` is the zone centre. The statistics target is ``target_atr`` ATRs from the close and
the invalidation ``stop_atr`` ATRs beyond the far edge of the zone.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.enums import Side
from backtestlab.core.interfaces import KeyPoint, PatternEvent, TrendLine
from backtestlab.core.registry import register_pattern
from backtestlab.patterns.chart_base import ChartDetector, ChartParams, Frame, clip01
from backtestlab.patterns.pivots import Pivot, find_pivots


class ZoneParams(ChartParams):
    tolerance_pct: float = Field(default=1.5, gt=0, description="Zone width tolerance, %")
    min_touches: int = Field(default=3, ge=2, description="Pivots that make a zone")
    lookback_bars: int = Field(default=250, ge=1, description="Pivots older than this expire")
    target_atr: float = Field(default=3.0, gt=0, description="Statistics target, ATRs")
    stop_atr: float = Field(default=0.5, ge=0, description="Stop beyond the zone edge, ATRs")


@dataclass
class _Zone:
    pivots: list[Pivot] = field(default_factory=list)
    emitted: bool = False

    @property
    def center(self) -> float:
        return float(np.mean([pv.price for pv in self.pivots]))


@register_pattern("support_resistance")
class SupportResistance(ChartDetector):
    """Support & Resistance zones: price levels touched by several swing points."""

    params_model = ZoneParams
    patterns = ("support_zone", "resistance_zone")

    def detect(self, bars: pd.DataFrame) -> list[PatternEvent]:
        p = self.params
        assert isinstance(p, ZoneParams)
        if len(bars) < 3:
            return []
        f = Frame(bars, p)
        zones: list[_Zone] = []
        events: list[PatternEvent] = []
        for pv in find_pivots(bars, p.pivot_params()):
            c = pv.confirmed_index
            for z in zones:
                z.pivots = [q for q in z.pivots if c - q.index <= p.lookback_bars]
            zones = [z for z in zones if z.pivots]
            near = [z for z in zones if not z.emitted and f.matches(z.center, pv.price, c)]
            if near:
                zone = min(near, key=lambda z: abs(z.center - pv.price))
                zone.pivots.append(pv)
            else:
                zone = _Zone([pv])
                zones.append(zone)
            if not zone.emitted and len(zone.pivots) >= p.min_touches:
                zone.emitted = True
                events.append(self._zone_event(f, zone, c))
        return events

    def _zone_event(self, f: Frame, zone: _Zone, c: int) -> PatternEvent:
        p = self.params
        assert isinstance(p, ZoneParams)
        prices = [pv.price for pv in zone.pivots]
        top, bottom, center = max(prices), min(prices), zone.center
        close = float(f.close[c])
        atr = float(f.atr[c]) if np.isfinite(f.atr[c]) else abs(close) * 0.01
        support = close >= center
        if support:
            target, stop = close + p.target_atr * atr, bottom - p.stop_atr * atr
        else:
            target, stop = close - p.target_atr * atr, top + p.stop_atr * atr
        tol = f.tol(center, c)
        first = min(pv.index for pv in zone.pivots)
        line_end = f.ts(c).to_pydatetime()
        lines = tuple(
            TrendLine(
                label=label,
                start=f.ts(first).to_pydatetime(),
                start_price=round(v, 4),
                end=line_end,
                end_price=round(v, 4),
            )
            for label, v in (("zone_top", top), ("zone_bottom", bottom))
        )
        return PatternEvent(
            pattern="support_zone" if support else "resistance_zone",
            timestamp=line_end,
            start=f.ts(first).to_pydatetime(),
            end=max(pv.timestamp for pv in zone.pivots).to_pydatetime(),
            direction=Side.LONG if support else Side.SHORT,
            confidence=round(
                float(
                    np.mean(
                        [
                            clip01(len(prices) / (p.min_touches + 2)),
                            clip01(1.0 - (top - bottom) / (2 * tol)) if tol > 0 else 0.0,
                        ]
                    )
                ),
                4,
            ),
            points=tuple(
                KeyPoint(
                    label=f"touch{k + 1}", timestamp=pv.timestamp.to_pydatetime(), price=pv.price
                )
                for k, pv in enumerate(sorted(zone.pivots, key=lambda q: q.index))
            ),
            lines=lines,
            level=round(center, 4),
            target=round(target, 4),
            invalidation=round(stop, 4),
            metadata={
                "touches": len(prices),
                "zone_top": round(top, 4),
                "zone_bottom": round(bottom, 4),
            },
        )
