"""Buy and hold: the baseline every strategy should beat."""

from __future__ import annotations

from collections.abc import Sequence

from backtestlab.core.enums import SignalAction
from backtestlab.core.interfaces import NoParams, Strategy, StrategyContext
from backtestlab.core.models import Signal
from backtestlab.core.registry import register_strategy


@register_strategy("buy_and_hold")
class BuyAndHold(Strategy[NoParams]):
    """Goes long on the first bar and holds until the data ends."""

    version = "1.0.0"

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if not ctx.is_flat or ctx.state.get("entered"):
            return []
        ctx.state["entered"] = True
        return [
            Signal(
                timestamp=ctx.bar.timestamp,
                instrument=ctx.instrument.key,
                action=SignalAction.ENTER_LONG,
                reason="initial entry",
            )
        ]
