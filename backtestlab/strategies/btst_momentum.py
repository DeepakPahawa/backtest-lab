"""BTST momentum: volume + momentum + near-52-week-high breakout, bought at the close.

From Dhan's "How to Find BTST Stocks at 3:15 PM?" screener. All five conditions are checked
on the daily bar; on 1D data the bar's close stands in for the 3:10-3:15 PM price. Run it with
the ``same_close`` fill model so the buy fills at that close; ``NextOpenExit`` sells at the
next session's open.
"""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from backtestlab.sdk import (
    ExitRule,
    IndicatorRequirement,
    NextOpenExit,
    Params,
    Signal,
    Strategy,
    StrategyContext,
    Timeframe,
    param,
    register_strategy,
)


class BtstMomentumParams(Params):
    rsi_length: int = param(14, ge=2, le=50, step=1, description="RSI length")
    rsi_min: float = param(65.0, ge=40, le=90, step=5, description="RSI must be above this")
    volume_length: int = param(10, ge=2, le=50, step=5, description="Average volume lookback")
    volume_mult: float = param(
        2.0, ge=1.0, le=5.0, step=0.5, description="Volume >= mult x average volume"
    )
    high_length: int = param(250, ge=20, le=500, step=50, description="52-week high lookback")
    near_high_pct: float = param(
        90.0, ge=50, le=100, step=5, description="Today's high >= this % of the N-day high"
    )


@register_strategy("btst_momentum")
class BtstMomentum(Strategy[BtstMomentumParams]):
    """BTST: RSI > 65, volume >= 2x 10-day average, open and close above yesterday's,
    high within 10% of the 250-day high; buy at the close, sell at the next open."""

    params_model = BtstMomentumParams
    version = "1.0.0"

    def primary_timeframe(self) -> Timeframe:
        return Timeframe.D1

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        return (IndicatorRequirement("rsi", {"length": self.params.rsi_length}, alias="rsi"),)

    def exits(self) -> tuple[ExitRule, ...]:
        return (NextOpenExit(),)

    def prepare(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        out = bars.copy()
        # average of the previous N sessions' volume (today excluded)
        avg_vol = out["volume"].shift(1).rolling(p.volume_length).mean()
        year_high = out["high"].rolling(p.high_length).max()
        out["avg_volume"] = avg_vol
        out["setup"] = (
            (out["rsi"] > p.rsi_min)
            & (out["volume"] >= p.volume_mult * avg_vol)
            & (out["open"] > out["open"].shift(1))
            & (out["close"] > out["close"].shift(1))
            & (out["high"] >= p.near_high_pct / 100.0 * year_high)
        )
        return out

    def warmup_bars(self) -> int:
        p = self.params
        return max(p.rsi_length + 1, p.volume_length + 1, p.high_length)

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if ctx.is_flat and ctx.bar["setup"]:
            vol = ctx.bar["volume"] / ctx.bar["avg_volume"]
            return [ctx.enter_long(f"BTST: RSI {ctx.indicator('rsi'):.0f}, vol {vol:.1f}x")]
        return []
