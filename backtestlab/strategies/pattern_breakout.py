"""Chart-pattern breakout traded to the pattern's measured target."""

from __future__ import annotations

from collections.abc import Sequence

from backtestlab.sdk import (
    ExitRule,
    Params,
    PatternRequirement,
    Side,
    Signal,
    Strategy,
    StrategyContext,
    TimeExit,
    TrailingStop,
    param,
    register_strategy,
)

BULLISH = ("double_bottom", "inverse_head_and_shoulders")
BEARISH = ("double_top", "head_and_shoulders")


class PatternBreakoutParams(Params):
    allow_short: bool = param(False, description="Also trade double tops / head & shoulders")
    min_confidence: float = param(0.0, ge=0, le=1, step=0.1, description="Skip weaker patterns")
    max_bars: int = param(
        40, ge=1, le=250, step=10, low=10, high=100, description="Time exit after N bars"
    )
    trail_pct: float = param(
        0.0, ge=0, le=20, step=1, high=10, description="Trailing stop % (0: none)"
    )


@register_strategy("pattern_breakout")
class PatternBreakout(Strategy[PatternBreakoutParams]):
    """Double bottom / inverse H&S breakout to the pattern target, stopped at invalidation.

    Enters on the close that confirms the pattern; with ``allow_short`` also shorts double
    tops and head & shoulders.
    """

    params_model = PatternBreakoutParams

    def required_patterns(self) -> tuple[PatternRequirement, ...]:
        names = BULLISH + (BEARISH if self.params.allow_short else ())
        return tuple(PatternRequirement(n) for n in names)

    def exits(self) -> tuple[ExitRule, ...]:
        rules: list[ExitRule] = [TimeExit(self.params.max_bars)]
        if self.params.trail_pct > 0:
            rules.append(TrailingStop(pct=self.params.trail_pct))
        return tuple(rules)

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if not ctx.is_flat:
            return []
        for ev in reversed(ctx.patterns(within=0)):
            if ev.confidence < self.params.min_confidence or ev.direction is None:
                continue
            if ev.direction is Side.LONG:
                return [
                    ctx.enter_long(
                        ev.pattern,
                        stop_loss=ev.invalidation,
                        target=ev.target,
                        pattern=ev.pattern,
                        pattern_confidence=ev.confidence,
                    )
                ]
            if self.params.allow_short:
                return [
                    ctx.enter_short(
                        ev.pattern,
                        stop_loss=ev.invalidation,
                        target=ev.target,
                        pattern=ev.pattern,
                        pattern_confidence=ev.confidence,
                    )
                ]
        return []
