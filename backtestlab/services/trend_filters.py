"""Entry filters: extra conditions any strategy's buy signal can be required to pass.

Rules:

* A filter is a named rule expression (the same language as a YAML strategy, see
  ``docs/strategies.md``) with ``{within}`` standing for a number of bars. It is ANDed into the
  chosen strategy's ``entry_long``: a buy signal counts only on bars where every chosen filter
  is true. Exits are untouched.
* Filters read only bars up to the signal bar (the RSI divergence ones use ``rsi_div``, whose
  swing points are known only ``pivot_right`` bars after the low), so no lookahead is added.
* The same expression works inside a YAML strategy, e.g. ``"RSI_DIV().bull_age <= 10"``.
* Trend filters (EMA), ``rsi_above`` (the user's level, 0..100) and ``below_vp_vah`` look
  only at the signal bar and ignore N.
  Volume Profile filters use the previous *completed* period's POC / VAL / VAH, so the current
  period's bars never feed the level. ``volume_surge`` compares each bar's volume with the
  average of the 20 bars before it.
* A market filter (NIFTY above its average) needs another instrument's bars, which a rule
  expression cannot see, so it is not here.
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
    """Rule expression; ``{within}`` is the look-back in bars, ``{span}`` is ``within + 1``
    (the number of bars from N bars ago up to now, for ``highest`` / ``lowest``)."""

    def expression(self, within: int, rsi_above: float | None = None) -> str:
        """The rule text. A blank RSI level is 0, which every RSI value is above."""
        return self.rule.format(
            within=int(within),
            span=int(within) + 1,
            rsi_above=f"{0.0 if rsi_above is None else float(rsi_above):g}",
        )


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
        # Trend: which way to trade. These ignore N.
        EntryFilter(
            "above_ema200",
            "Above EMA 200",
            "Buy only when the close is above its 200-bar EMA (ignores N).",
            "close > EMA(200, close)",
        ),
        EntryFilter(
            "ema_9_26",
            "EMA 9 above EMA 26",
            "Buy only when the 9-bar EMA of the close is above the 26-bar EMA (ignores N).",
            "EMA(9, close) > EMA(26, close)",
        ),
        EntryFilter(
            "rsi_above",
            "RSI above",
            "Buy only when RSI(14) of the close is above the level you type (ignores N).",
            "RSI(14, close) > {rsi_above}",
        ),
        EntryFilter(
            "ema_uptrend",
            "EMA 50/200 uptrend",
            "Buy only when close > EMA 50 > EMA 200 (ignores N).",
            "close > EMA(50, close) and EMA(50, close) > EMA(200, close)",
        ),
        # Location: buy at a level where volume traded. VOLUME_PROFILE() is the previous
        # completed period's profile (month on daily bars), so it holds no current-period bars.
        EntryFilter(
            "vp_value_support",
            "Pullback to Volume Profile value",
            "Buy only if a low in the last N+1 bars touched the previous period's Volume Profile "
            "POC (month on daily bars) and the close is still above its value-area low (VAL).",
            "lowest(low, {span}) <= VOLUME_PROFILE().poc and close > VOLUME_PROFILE().val",
        ),
        EntryFilter(
            "vp_val_reclaim",
            "Volume Profile VAL reclaim",
            "Buy only if a low in the last N+1 bars broke below the previous period's value-area "
            "low (VAL) and the close is back above it: a failed breakdown.",
            "lowest(low, {span}) < VOLUME_PROFILE().val and close > VOLUME_PROFILE().val",
        ),
        EntryFilter(
            "below_vp_vah",
            "Below Volume Profile VAH",
            "Skip buys when the close is above the previous period's value-area high (VAH), "
            "i.e. stretched above value (ignores N).",
            "close <= VOLUME_PROFILE().vah",
        ),
        # Participation: real buying behind the signal.
        EntryFilter(
            "volume_surge",
            "Volume surge",
            "Buy only if volume on one of the last N+1 bars was at least 1.5x its prior 20-bar "
            "average.",
            "highest(volume / average(volume, 20)[1], {span}) >= 1.5",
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


def apply(
    strategy: RuleStrategy,
    names: list[str],
    within: int,
    rsi_above: float | None = None,
) -> RuleStrategy:
    """AND the chosen filters into ``strategy``'s ``entry_long`` (this instance only)."""
    if not names:
        return strategy
    node: Node = strategy.conditions["entry_long"]
    for name in names:
        node = Binary(0, "and", node, parse(FILTERS[name].expression(within, rsi_above)))
    # An instance attribute shadows the class-level rules for this run only.
    setattr(strategy, "conditions", {**strategy.conditions, "entry_long": node})  # noqa: B010
    return strategy
