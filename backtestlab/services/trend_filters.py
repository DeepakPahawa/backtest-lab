"""Entry filters: extra conditions any strategy's buy signal can be required to pass.

Rules:

* A filter is a named rule expression (the same language as a YAML strategy, see
  ``docs/strategies.md``) with ``{within}`` standing for a number of bars. It is ANDed into the
  chosen strategy's ``entry_long``: a buy signal counts only on bars where every chosen filter
  is true. Exits are untouched.
* Filters read only bars up to the signal bar (the RSI divergence ones use ``rsi_div``, whose
  swing points are known only ``pivot_right`` bars after the low), so no lookahead is added.
* The same expression works inside a YAML strategy, e.g. ``"RSI_DIV().bull_age <= 10"``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backtestlab.sdk.expr import Binary, Node, parse
from backtestlab.sdk.rules import RuleStrategy


@dataclass(frozen=True, slots=True)
class EntryFilter:
    name: str
    title: str
    description: str
    rule: str
    """Rule expression; ``{within}`` is replaced by the look-back in bars."""

    def expression(self, within: int) -> str:
        return self.rule.format(within=int(within))


FILTERS: dict[str, EntryFilter] = {
    f.name: f
    for f in (
        EntryFilter(
            "rsi_bull_div",
            "Bullish RSI divergence",
            "Buy only within N bars of a confirmed bullish RSI divergence "
            "(price lower low, RSI(14) higher low, first RSI low at or below 40).",
            "RSI_DIV().bull_age <= {within}",
        ),
        EntryFilter(
            "rsi_hidden_bull_div",
            "Hidden bullish RSI divergence",
            "Buy only within N bars of a confirmed hidden bullish RSI divergence "
            "(price higher low, RSI(14) lower low): a pullback in an uptrend.",
            "RSI_DIV().hidden_bull_age <= {within}",
        ),
        EntryFilter(
            "rsi_any_bull_div",
            "Any bullish RSI divergence",
            "Buy only within N bars of a regular or hidden bullish RSI divergence.",
            "RSI_DIV().bull_age <= {within} or RSI_DIV().hidden_bull_age <= {within}",
        ),
        EntryFilter(
            "no_rsi_bear_div",
            "No bearish RSI divergence",
            "Skip buys within N bars of a confirmed bearish RSI divergence "
            "(price higher high, RSI(14) lower high, first RSI high at or above 60).",
            "not (RSI_DIV().bear_age <= {within})",
        ),
    )
}

DEFAULT_WITHIN = 10


def describe() -> list[dict[str, Any]]:
    """The catalogue for ``GET /<page>/options``."""
    return [
        {"name": f.name, "title": f.title, "description": f.description, "rule": f.rule}
        for f in FILTERS.values()
    ]


def unknown(names: list[str]) -> list[str]:
    return [n for n in names if n not in FILTERS]


def apply(strategy: RuleStrategy, names: list[str], within: int) -> RuleStrategy:
    """AND the chosen filters into ``strategy``'s ``entry_long`` (this instance only)."""
    if not names:
        return strategy
    node: Node = strategy.conditions["entry_long"]
    for name in names:
        node = Binary(0, "and", node, parse(FILTERS[name].expression(within)))
    # An instance attribute shadows the class-level rules for this run only.
    setattr(strategy, "conditions", {**strategy.conditions, "entry_long": node})  # noqa: B010
    return strategy
