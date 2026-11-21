"""RSI mean reversion: buy the oversold bounce."""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from backtestlab.indicators.signals import crossover
from backtestlab.sdk import (
    AtrStop,
    ExitRule,
    IndicatorExit,
    IndicatorRequirement,
    Params,
    Signal,
    Strategy,
    StrategyContext,
    TimeExit,
    param,
    register_strategy,
)


class RsiMeanReversionParams(Params):
    length: int = param(14, ge=2, le=50, step=1, description="RSI length")
    oversold: float = param(30.0, ge=5, le=50, step=5, description="Buy when RSI crosses up here")
    exit_level: float = param(55.0, ge=30, le=90, step=5, description="Exit when RSI is above")
    trend_length: int = param(
        200, ge=0, le=400, step=50, description="Only buy above this SMA (0: no trend filter)"
    )
    atr_stop: float = param(2.0, ge=0, le=10, step=0.5, description="ATR stop multiple (0: none)")
    max_bars: int = param(
        15, ge=1, le=200, step=5, low=5, high=50, description="Time exit after N bars"
    )


@register_strategy("rsi_mean_reversion")
class RsiMeanReversion(Strategy[RsiMeanReversionParams]):
    """RSI oversold bounce: buy RSI crossing back above oversold, sell on recovery.

    Optional long-SMA trend filter; exits when RSI clears ``exit_level``, on an ATR stop, or
    after ``max_bars``.
    """

    params_model = RsiMeanReversionParams

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        p = self.params
        reqs = [IndicatorRequirement("rsi", {"length": p.length}, alias="rsi")]
        if p.trend_length:
            reqs.append(IndicatorRequirement("sma", {"length": p.trend_length}, alias="trend"))
        return tuple(reqs)

    def exits(self) -> tuple[ExitRule, ...]:
        p = self.params
        rules: list[ExitRule] = [
            IndicatorExit(
                lambda ctx, pos: ctx.indicator("rsi") > p.exit_level, f"RSI > {p.exit_level:g}"
            ),
            TimeExit(p.max_bars),
        ]
        if p.atr_stop > 0:
            rules.insert(0, AtrStop(p.atr_stop))
        return tuple(rules)

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        out = bars.copy()
        setup = crossover(out["rsi"], self.params.oversold)
        if self.params.trend_length:
            setup &= out["close"] > out["trend"]
        out["setup"] = setup
        return out

    def warmup_bars(self) -> int:
        return max(self.params.length, self.params.trend_length)

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if ctx.is_flat and ctx.bar["setup"]:
            return [ctx.enter_long(f"RSI back above {self.params.oversold:g}")]
        return []
