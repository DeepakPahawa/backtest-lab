"""The SMA/EMA crossover traded as futures and as options, with NO change to its logic.

Signals come from the underlying's own bars; only ``default_execution`` differs. The same
switch is available for any strategy at run time:
``backtestlab strategy run sma_crossover NIFTY --execute option --strike ATM``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from backtestlab.sdk import register_strategy
from backtestlab.strategies.sma_crossover import SmaCrossover


@register_strategy("sma_crossover_future")
class SmaCrossoverFuture(SmaCrossover):
    """MA crossover on the underlying, executed in its near-month future (1 lot)."""

    default_execution: ClassVar[str | Mapping[str, Any]] = {
        "type": "future",
        "which": "near",
        "lots": 1,
    }


@register_strategy("sma_crossover_option")
class SmaCrossoverOption(SmaCrossover):
    """MA crossover on the underlying, executed by buying ATM weekly CE (long) / PE (short)."""

    default_execution: ClassVar[str | Mapping[str, Any]] = {
        "type": "option",
        "strike": "ATM",
        "expiry": "weekly",
        "lots": 1,
    }
