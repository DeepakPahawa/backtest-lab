"""Trade success/failure classification and success-rate arithmetic."""

from __future__ import annotations

from collections.abc import Iterable

from backtestlab.core.enums import TradeOutcome


def classify_outcome(net_pnl: float, breakeven_band: float = 0.0) -> TradeOutcome:
    """SUCCESS if net P&L (after costs) exceeds the band, FAILURE if below its negative,
    else BREAKEVEN. With the default band of 0, only an exact 0 is a breakeven."""
    if breakeven_band < 0:
        raise ValueError("breakeven_band must be >= 0")
    if net_pnl > breakeven_band:
        return TradeOutcome.SUCCESS
    if net_pnl < -breakeven_band:
        return TradeOutcome.FAILURE
    return TradeOutcome.BREAKEVEN


def success_rate(outcomes: Iterable[TradeOutcome]) -> float | None:
    """Successes / (successes + failures) * 100. Breakevens are excluded.
    Returns ``None`` when there are no decided trades."""
    wins = losses = 0
    for o in outcomes:
        if o is TradeOutcome.SUCCESS:
            wins += 1
        elif o is TradeOutcome.FAILURE:
            losses += 1
    decided = wins + losses
    return None if decided == 0 else 100.0 * wins / decided
