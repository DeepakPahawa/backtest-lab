"""Intraday price vs VWAP, filtered by the monthly anchored VWAP on the daily chart."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import pandas as pd

from backtestlab.indicators.signals import crossover, crossunder
from backtestlab.sdk import (
    AtrStop,
    EndOfDayExit,
    ExitRule,
    IndicatorExit,
    IndicatorRequirement,
    Params,
    Signal,
    Strategy,
    StrategyContext,
    Timeframe,
    param,
    register_strategy,
)

D1 = Timeframe.D1


class PriceVsVwapParams(Params):
    timeframe: Literal["1H", "4H"] = param(
        "1H", choices=("1H", "4H"), description="Intraday signal timeframe"
    )
    anchor: Literal["week", "month", "quarter", "year"] = param(
        "month", choices=("week", "month", "quarter"), description="Daily anchored-VWAP period"
    )
    allow_short: bool = param(True, description="Also short below both VWAPs")
    atr_stop: float = param(1.5, ge=0, le=10, step=0.5, description="ATR stop multiple (0: none)")
    end_of_day: bool = param(True, description="Flat at the end of every session")


@register_strategy("price_vs_vwap")
class PriceVsVwap(Strategy[PriceVsVwapParams]):
    """Intraday (1H/4H) close crossing session VWAP, with the daily anchored VWAP's trend.

    Longs only while the last daily close is above the D1 anchored VWAP, shorts only below
    it; exits on the cross back, an ATR stop, or the end of the session.
    """

    params_model = PriceVsVwapParams

    def primary_timeframe(self) -> Timeframe:
        return Timeframe.parse(self.params.timeframe)

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        return (D1,)

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        return (
            IndicatorRequirement("vwap", {"anchor": "session"}, alias="vwap"),
            IndicatorRequirement(
                "vwap", {"anchor": self.params.anchor}, alias="avwap", timeframe=D1
            ),
        )

    def exits(self) -> tuple[ExitRule, ...]:
        rules: list[ExitRule] = [
            IndicatorExit(_crossed_back, "crossed back through VWAP"),
        ]
        if self.params.atr_stop > 0:
            rules.insert(0, AtrStop(self.params.atr_stop))
        if self.params.end_of_day:
            rules.append(EndOfDayExit())
        return tuple(rules)

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        out = bars.copy()
        out["up"] = crossover(out["close"], out["vwap"])
        out["down"] = crossunder(out["close"], out["vwap"])
        return out

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if not ctx.ready(D1):
            return []
        daily_close = ctx.data(D1).value("close")
        avwap = ctx.indicator("avwap", D1)
        if pd.isna(avwap):
            return []
        if ctx.bar["up"] and daily_close > avwap:
            return [ctx.enter_long("close > VWAP, day above anchored VWAP")]
        if self.params.allow_short and ctx.bar["down"] and daily_close < avwap:
            return [ctx.enter_short("close < VWAP, day below anchored VWAP")]
        return []


def _crossed_back(ctx: StrategyContext, pos: object) -> bool:
    side = getattr(pos, "side", None)
    return bool(ctx.bar["down"]) if side and side.sign > 0 else bool(ctx.bar["up"])
