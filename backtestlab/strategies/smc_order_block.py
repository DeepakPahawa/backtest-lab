"""Smart Money Concepts: trade the first retest of an order block that caused a structure break.

The story the rules tell (long side; shorts mirror it):

1. *Liquidity*: price sweeps a swing low (wicks under it, closes back above), optional.
2. *Structure*: a close above a swing high (BOS / CHoCH) turns the trend up.
3. *Footprint*: the last down candle before that impulse is the order block (OB), optionally
   only when the impulse left a Fair Value Gap.
4. *Entry*: price returns to the OB for the first time while the trend is still up and the close
   sits in the discount half (below the range midpoint). Fill at the next bar's open.
5. *Exit*: ATR stop, R-multiple target, time exit.

Every input is the ``smc`` indicator, which only uses closed bars, so nothing looks ahead.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pandas as pd

from backtestlab.sdk import (
    AtrStop,
    ExitRule,
    IndicatorRequirement,
    Params,
    RiskRewardTarget,
    Signal,
    Strategy,
    StrategyContext,
    TimeExit,
    param,
    register_strategy,
)


class SmcOrderBlockParams(Params):
    swing: int = param(3, ge=2, le=10, step=1, description="Bars each side of a swing point")
    require_fvg: bool = param(True, description="Order block must come with a Fair Value Gap")
    require_sweep: bool = param(False, description="Need a liquidity sweep shortly before entry")
    sweep_lookback: int = param(
        30, ge=5, le=100, step=5, description="Bars back in which a sweep counts"
    )
    discount_only: bool = param(True, description="Buy in discount / sell in premium only")
    allow_short: bool = param(False, description="Also short bearish order blocks")
    atr_stop: float = param(1.5, ge=0.5, le=6, step=0.5, description="ATR(14) stop multiple")
    rr: float = param(2.0, ge=0.5, le=5, step=0.5, description="Target in R")
    max_bars: int = param(
        40, ge=5, le=200, step=5, low=10, high=80, description="Time exit after N bars"
    )


@register_strategy("smc_order_block")
class SmcOrderBlock(Strategy[SmcOrderBlockParams]):
    """SMC: BOS/CHoCH + first order-block retest in discount (optional sweep and FVG)."""

    params_model = SmcOrderBlockParams
    version = "0.1.0"

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        p = self.params
        return (
            IndicatorRequirement(
                "smc", {"swing": p.swing, "require_fvg": p.require_fvg}, alias="smc"
            ),
        )

    def exits(self) -> tuple[ExitRule, ...]:
        p = self.params
        return (AtrStop(p.atr_stop), RiskRewardTarget(p.rr), TimeExit(p.max_bars))

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        out = bars.copy()
        sweep = out["smc_sweep"]
        out["recent_bull_sweep"] = (sweep > 0).astype(float).rolling(
            p.sweep_lookback, min_periods=1
        ).max() > 0
        out["recent_bear_sweep"] = (sweep < 0).astype(float).rolling(
            p.sweep_lookback, min_periods=1
        ).max() > 0
        return out

    def _setup(self, b: Any) -> int:
        """+1 long setup, -1 short setup, 0 none, from the prepared bar."""
        p = self.params
        signal, trend, pos = b["smc_ob_signal"], b["smc_trend"], b["smc_range_pos"]
        if signal > 0 and trend > 0:
            side, in_zone, swept = 1, pos < 0.5, b["recent_bull_sweep"]
        elif p.allow_short and signal < 0 and trend < 0:
            side, in_zone, swept = -1, pos > 0.5, b["recent_bear_sweep"]
        else:
            return 0
        if (p.discount_only and not in_zone) or (p.require_sweep and not swept):
            return 0
        return side

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if not ctx.is_flat:
            return []
        side = self._setup(ctx.bar)
        if side > 0:
            return [ctx.enter_long("retest of bullish order block after structure break up")]
        if side < 0:
            return [ctx.enter_short("retest of bearish order block after structure break down")]
        return []
