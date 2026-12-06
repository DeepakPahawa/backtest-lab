"""Strategy SDK: everything a strategy file needs, in one import.

    from backtestlab.sdk import *  # noqa: F403

    class Params_(Params):
        fast: int = param(10, ge=2, le=100, step=5, description="Fast MA")

    @register_strategy("my_strategy")
    class MyStrategy(Strategy[Params_]):
        params_model = Params_
        def required_indicators(self):
            return (IndicatorRequirement("ema", {"length": self.params.fast}, alias="fast"),)
        def exits(self):
            return (AtrStop(2.0), RiskRewardTarget(2.0))
        def on_bar(self, ctx):
            return [ctx.enter_long("ema up")] if ctx.close > ctx.indicator("fast") else []

See ``docs/strategies.md``.
"""

from backtestlab.core.enums import ExitReason, Side, SignalAction
from backtestlab.core.exits import (
    AtrStop,
    AtrTarget,
    EndOfDayExit,
    ExitDecision,
    ExitRule,
    FixedStop,
    FixedTarget,
    IndicatorExit,
    NextOpenExit,
    RiskRewardTarget,
    TimeExit,
    TrailingStop,
)
from backtestlab.core.interfaces import (
    FrameSet,
    IndicatorRequirement,
    NoParams,
    Params,
    PatternRequirement,
    SearchDim,
    Strategy,
    StrategyContext,
    TimeframeNotReadyError,
    VectorSignals,
    param,
)
from backtestlab.core.models import Instrument, Position, Signal, Trade
from backtestlab.core.registry import register_strategy
from backtestlab.core.timeframe import Timeframe

__all__ = [
    "AtrStop",
    "AtrTarget",
    "EndOfDayExit",
    "ExitDecision",
    "ExitReason",
    "ExitRule",
    "FixedStop",
    "FixedTarget",
    "FrameSet",
    "IndicatorExit",
    "IndicatorRequirement",
    "Instrument",
    "NextOpenExit",
    "NoParams",
    "Params",
    "PatternRequirement",
    "Position",
    "RiskRewardTarget",
    "SearchDim",
    "Side",
    "Signal",
    "SignalAction",
    "Strategy",
    "StrategyContext",
    "TimeExit",
    "Timeframe",
    "TimeframeNotReadyError",
    "Trade",
    "TrailingStop",
    "VectorSignals",
    "param",
    "register_strategy",
]
