"""Moving-average crossover: the classic trend follower."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, Self

import pandas as pd
from pydantic import model_validator

from backtestlab.indicators.signals import crossover, crossunder
from backtestlab.sdk import (
    AtrStop,
    ExitRule,
    IndicatorRequirement,
    Params,
    Signal,
    Strategy,
    StrategyContext,
    VectorSignals,
    param,
    register_strategy,
)


class SmaCrossoverParams(Params):
    fast: int = param(20, ge=2, le=200, step=5, description="Fast MA length")
    slow: int = param(50, ge=3, le=400, step=10, description="Slow MA length")
    ma: Literal["sma", "ema"] = param("ema", choices=("sma", "ema"), description="MA type")
    allow_short: bool = param(False, description="Go short on the cross down (else just exit)")
    atr_stop: float = param(0.0, ge=0, le=10, step=0.5, description="ATR stop multiple (0: none)")

    @model_validator(mode="after")
    def _order(self) -> Self:
        if self.fast >= self.slow:
            raise ValueError("fast must be shorter than slow")
        return self


@register_strategy("sma_crossover")
class SmaCrossover(Strategy[SmaCrossoverParams]):
    """Fast/slow SMA or EMA crossover: long on the cross up, exit (or short) on the cross down."""

    params_model = SmaCrossoverParams
    version = "1.0.0"

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        p = self.params
        return (
            IndicatorRequirement(p.ma, {"length": p.fast}, alias="fast_ma"),
            IndicatorRequirement(p.ma, {"length": p.slow}, alias="slow_ma"),
        )

    def exits(self) -> tuple[ExitRule, ...]:
        return (AtrStop(self.params.atr_stop),) if self.params.atr_stop > 0 else ()

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        out = bars.copy()
        out["cross_up"] = crossover(out["fast_ma"], out["slow_ma"])
        out["cross_down"] = crossunder(out["fast_ma"], out["slow_ma"])
        return out

    def warmup_bars(self) -> int:
        return self.params.slow

    def vector_signals(self, bars: pd.DataFrame) -> VectorSignals | None:
        """Fast path (long-only, no stop): same trades as ``on_bar``."""
        p = self.params
        if p.allow_short or p.atr_stop > 0:
            return None
        return VectorSignals(
            bars["cross_up"].astype(bool),
            bars["cross_down"].astype(bool),
            entry_reason=f"{p.ma}{p.fast} > {p.slow}",
            exit_reason="cross down",
        )

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if ctx.bar["cross_up"]:
            return [ctx.enter_long(f"{self.params.ma}{self.params.fast} > {self.params.slow}")]
        if ctx.bar["cross_down"]:
            if self.params.allow_short:
                return [ctx.enter_short(f"{self.params.ma}{self.params.fast} < {self.params.slow}")]
            if ctx.is_long:
                return [ctx.exit("cross down")]
        return []
