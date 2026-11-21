"""Three-timeframe trend + pullback: weekly trend, daily pullback, 4H entry."""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from backtestlab.indicators.ema import EMA
from backtestlab.indicators.rsi import RSI
from backtestlab.indicators.signals import crossover
from backtestlab.sdk import (
    AtrStop,
    ExitRule,
    FrameSet,
    Params,
    RiskRewardTarget,
    Signal,
    Strategy,
    StrategyContext,
    TimeExit,
    Timeframe,
    param,
    register_strategy,
)

H4, D1, W1 = Timeframe.H4, Timeframe.D1, Timeframe.W1


class MtfTrendPullbackParams(Params):
    weekly_ema: int = param(20, ge=5, le=60, step=5, description="W1 trend: close above this EMA")
    daily_rsi: int = param(14, ge=2, le=30, step=2, description="D1 RSI length")
    pullback_rsi: float = param(45.0, ge=20, le=60, step=5, description="D1 RSI below = pullback")
    pullback_days: int = param(
        5, ge=1, le=20, step=1, description="Pullback within the last N days"
    )
    entry_ema: int = param(20, ge=5, le=100, step=5, description="H4 entry: close crosses this EMA")
    atr_stop: float = param(2.0, ge=0.5, le=6, step=0.5, description="ATR(14) stop multiple")
    rr: float = param(2.0, ge=0.5, le=5, step=0.5, description="Target in R")
    max_bars: int = param(
        30, ge=1, le=200, step=5, low=10, high=60, description="Time exit after N 4H bars"
    )


@register_strategy("mtf_trend_pullback")
class MtfTrendPullback(Strategy[MtfTrendPullbackParams]):
    """W1 uptrend + D1 RSI pullback + 4H EMA reclaim; ATR stop, R target, time exit.

    Weekly close above its EMA, daily RSI below ``pullback_rsi`` within the last
    ``pullback_days`` days, then a 4H close crossing back above its EMA.
    """

    params_model = MtfTrendPullbackParams

    def primary_timeframe(self) -> Timeframe:
        return H4

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        return (D1, W1)

    def exits(self) -> tuple[ExitRule, ...]:
        p = self.params
        return (AtrStop(p.atr_stop), RiskRewardTarget(p.rr), TimeExit(p.max_bars))

    def prepare_frames(self, frames: FrameSet) -> pd.DataFrame:
        p = self.params
        out = frames.primary.copy()
        w1 = frames[W1]
        weekly_up = w1["close"] > EMA.from_config({"length": p.weekly_ema}).compute(w1)
        d1 = frames[D1]
        rsi = RSI.from_config({"length": p.daily_rsi}).compute(d1)
        pulled = (rsi < p.pullback_rsi).astype(float).rolling(p.pullback_days, min_periods=1).max()
        out["weekly_up"] = frames.align(weekly_up.astype(float), W1) > 0
        out["pullback"] = frames.align(pulled, D1) > 0
        ema = EMA.from_config({"length": p.entry_ema}).compute(out)
        out["trigger"] = crossover(out["close"], ema)
        return out

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        b = ctx.bar
        if ctx.is_flat and b["weekly_up"] and b["pullback"] and b["trigger"]:
            return [ctx.enter_long("W1 up, D1 pullback, 4H trigger")]
        return []
