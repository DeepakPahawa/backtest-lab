"""The exit strategy a trend-plan page user picks: exit signal, stop-loss, time exit, target.

Rules:

* **Default changes nothing.** With every field at its default a page behaves exactly as before
  (ETF Trend Plan: sell at +target %, no stop; Stock Trend Plan: the strategy's own exits). Any
  other choice builds an :class:`ExitPlan` from the page's baseline plus the choices, and the
  shared simulator (``etf_trend_plan.simulate`` + ``trend_exits.Tracker``) applies it.
* **Exit signals** (``exit_rules``): any number of named rule expressions (same language as a
  YAML strategy), joined with **OR**: the position is sold when *any* of them fires. They
  *replace* the strategy's ``exit_long``. Each is read on a closed bar and the sell fills at the
  next open. ``strategy`` adds the strategy's own ``exit_long`` to the OR; ``none`` (alone) has no
  signal exit; an empty list keeps the page's own exits. ``ema_cross_down:F:S`` is "EMA F crosses
  below EMA S" with lengths you choose.
* **Stop-loss** (``stop_mode``): ``pct`` below the fill, ``trail_pct`` below the best high since
  entry, ``prev_low`` the low of the signal candle (the last closed candle before the buy),
  ``low_n`` the lowest low of the last N candles up to the signal candle. A buy that opens at or
  below a candle-low stop is cancelled (the setup already failed). Stops are checked from the buy
  day; a gap below fills at the open; stop wins a same-bar tie (``trend_exits`` docstring).
* **Target** (``exit_target_pct``): sell at this % above the fill, replacing the page target.
  Together with ``stop_mode="pct"`` it is a plain "target 10 / stop 5" bracket around the buy.
* No lookahead: every level uses bars up to the signal bar, every rule exit fills a bar later.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd

from backtestlab.sdk.expr import parse
from backtestlab.sdk.rules import RuleStrategy
from backtestlab.services.common import ServiceError
from backtestlab.services.trend_exits import ExitPlan

if TYPE_CHECKING:
    from backtestlab.services.etf_trend_plan import Panel

StopMode = Literal["default", "none", "pct", "trail_pct", "prev_low", "low_n"]


@dataclass(frozen=True, slots=True)
class ExitRule:
    name: str
    title: str
    description: str
    rule: str  # a rule expression, true on the bar the position should be sold at the next open


EXIT_RULES: dict[str, ExitRule] = {
    r.name: r
    for r in (
        ExitRule(
            "rsi_bear_div",
            "Bearish RSI divergence",
            "Sell at the next open after a bearish RSI divergence is confirmed (price higher "
            "high, RSI(14) lower high, first RSI high at or above 60).",
            "RSI_DIV().bear_age <= 0",
        ),
        ExitRule(
            "rsi_any_bear_div",
            "Any bearish RSI divergence",
            "Sell after a regular or hidden bearish RSI divergence is confirmed.",
            "RSI_DIV().bear_age <= 0 or RSI_DIV().hidden_bear_age <= 0",
        ),
        ExitRule(
            "close_below_ema20",
            "Close below EMA 20",
            "Sell the bar after a close below the 20-bar EMA.",
            "close < EMA(20, close)",
        ),
        ExitRule(
            "close_below_ema50",
            "Close below EMA 50",
            "Sell the bar after a close below the 50-bar EMA.",
            "close < EMA(50, close)",
        ),
        ExitRule(
            "rsi_overbought",
            "RSI(14) above 70",
            "Sell the bar after RSI(14) closes above 70.",
            "RSI(14) > 70",
        ),
        ExitRule(
            "close_below_10d_low",
            "Close below the 10-day low",
            "Sell the bar after a close below the lowest low of the previous 10 bars.",
            "close < lowest(low, 10)[1]",
        ),
    )
}
SPECIAL_RULES = ("strategy", "none")
EMA_CROSS = "ema_cross_down"


def rule_for(token: str) -> ExitRule | None:
    """The rule a token names: a catalogue rule or ``ema_cross_down:F:S`` (None if neither)."""
    if token in EXIT_RULES:
        return EXIT_RULES[token]
    parts = token.split(":")
    if len(parts) == 3 and parts[0] == EMA_CROSS and parts[1].isdigit() and parts[2].isdigit():
        fast, slow = int(parts[1]), int(parts[2])
        if 2 <= fast < slow <= 400:
            return ExitRule(
                token,
                f"EMA {fast} crosses below EMA {slow}",
                f"Sell the bar after EMA {fast} crosses below EMA {slow}.",
                f"crossunder(EMA({fast}, close), EMA({slow}, close))",
            )
    return None


STOP_MODES: list[dict[str, str]] = [
    {"name": "default", "title": "Page default", "unit": ""},
    {"name": "none", "title": "No stop-loss", "unit": ""},
    {"name": "pct", "title": "Fixed % below entry", "unit": "%"},
    {"name": "trail_pct", "title": "Trailing % below the high", "unit": "%"},
    {"name": "prev_low", "title": "Low of the previous candle", "unit": ""},
    {"name": "low_n", "title": "Lowest low of the last N candles", "unit": "candles"},
]


def describe() -> dict[str, Any]:
    """Catalogue for ``GET /<page>/options``."""
    return {
        "exit_rules": [
            {"name": r.name, "title": r.title, "description": r.description, "rule": r.rule}
            for r in EXIT_RULES.values()
        ],
        "stop_modes": STOP_MODES,
    }


def unknown_rules(tokens: list[str]) -> list[str]:
    bad = [t for t in tokens if rule_for(t) is None and t not in SPECIAL_RULES]
    if "none" in tokens and len(tokens) > 1:
        bad.append("none (cannot be combined with other exit signals)")
    return bad


def _tokens(key: str) -> list[str]:
    return [t for t in key.split(",") if t]


def apply_rule(strategy: RuleStrategy, key: str) -> RuleStrategy:
    """Make the OR of the keyed exit rules the strategy's ``exit_long`` (this instance only).

    ``key`` is the comma-joined tokens from :func:`panel_key`; with no catalogue rule in it the
    strategy keeps its own ``exit_long``."""
    tokens = _tokens(key)
    rules = [r for t in tokens if (r := rule_for(t)) is not None]
    if not rules:
        return strategy
    parts = [r.rule for r in rules]
    if "strategy" in tokens and strategy.texts.get("exit_long"):
        parts.append(strategy.texts["exit_long"])
    text = " or ".join(f"({p})" for p in parts) if len(parts) > 1 else parts[0]
    setattr(  # noqa: B010 (an instance attribute shadows the class-level rules for this run)
        strategy, "conditions", {**strategy.conditions, "exit_long": parse(text)}
    )
    setattr(strategy, "texts", {**strategy.texts, "exit_long": text})  # noqa: B010
    return strategy


def panel_key(rules: list[str], *, own_exit_default: bool) -> str:
    """Cache key part of the panel: the rules to compute, or "" for the strategy's own.

    ``own_exit_default``: the page always computes the strategy's ``exit_long`` (Stock Trend
    Plan), so a lone ``strategy`` needs no separate panel; the ETF page computes it only when
    asked."""
    tokens = sorted(set(rules) - {"none"})
    if any(rule_for(t) is not None for t in tokens):
        return ",".join(tokens)
    if "strategy" in tokens and not own_exit_default:
        return "strategy"
    return ""


def is_default(c: Any) -> bool:
    return (
        not c.exit_rules
        and c.stop_mode == "default"
        and c.time_exit_bars is None
        and c.use_target
        and c.exit_target_pct is None
    )


def _stop_label(c: Any) -> str:
    v = c.stop_value
    match c.stop_mode:
        case "none":
            return "No stop-loss"
        case "pct":
            return f"Stop-loss {v:g}% below the buy price"
        case "trail_pct":
            return f"Trailing stop {v:g}% below the highest high"
        case "prev_low":
            return "Stop-loss at the low of the previous candle (signal day)"
        case "low_n":
            return f"Stop-loss at the lowest low of the last {int(v)} candles"
    return ""


def _labels(plan: ExitPlan, c: Any, base: ExitPlan) -> tuple[str, ...]:
    """Plain-words list of the plan's rules (what the page shows under "Exits")."""
    out: list[str] = []
    if c.stop_mode in ("prev_low", "low_n"):
        out.append(_stop_label(c))
    elif plan.stop_level:  # the strategy's own level stop
        out += [x for x in base.labels if x.startswith("Stop-loss at")]
    if plan.stop_pct is not None:
        out.append(f"Stop-loss {plan.stop_pct:g}% below the buy price")
    if plan.stop_atr:
        out.append(f"Stop-loss {plan.stop_atr[0]:g} x ATR({plan.stop_atr[1]}) below the buy price")
    if plan.trail_pct is not None:
        out.append(f"Trailing stop {plan.trail_pct:g}% below the highest high")
    if plan.trail_atr:
        out.append(f"Trailing stop {plan.trail_atr[0]:g} x ATR({plan.trail_atr[1]})")
    if plan.target_pct is not None:
        out.append(f"Sell at +{plan.target_pct:g}%")
    if plan.target_atr:
        out.append(f"Target {plan.target_atr[0]:g} x ATR({plan.target_atr[1]}) above the buy price")
    if plan.target_rr is not None:
        out.append(f"Target {plan.target_rr:g}R")
    if plan.time_bars is not None:
        out.append(f"Time exit after {plan.time_bars} sessions")
    if plan.on_signal:
        names = [r.title for t in c.exit_rules if (r := rule_for(t)) is not None]
        if "strategy" in c.exit_rules or not names:
            names.append("the strategy's own exit rule")
        out.append(f"{' or '.join(names)} (sell at next open)")
    return tuple(out) or ("No exit rule: a position stays open",)


def build_plan(c: Any, base: ExitPlan, *, strategy_has_exit: bool) -> ExitPlan:
    """The plan for choice ``c`` on top of the page's baseline plan ``base``."""
    kw: dict[str, Any] = {}
    if c.exit_target_pct is not None:  # the user's own target: % above the buy price
        kw.update(target_pct=float(c.exit_target_pct), target_atr=None, target_rr=None)
    elif not c.use_target:
        kw.update(target_pct=None, target_atr=None, target_rr=None)
    if c.stop_mode != "default":
        kw.update(
            stop_atr=None,
            stop_pct=None,
            stop_level=False,
            trail_atr=None,
            trail_pct=None,
            trail_activate_pct=None,
        )
        if c.stop_mode == "pct":
            kw["stop_pct"] = float(c.stop_value)
        elif c.stop_mode == "trail_pct":
            kw["trail_pct"] = float(c.stop_value)
        elif c.stop_mode in ("prev_low", "low_n"):
            kw["stop_level"] = True
    if c.exit_rules == ["none"]:
        kw["on_signal"] = False
    elif c.exit_rules:
        if "strategy" in c.exit_rules and not strategy_has_exit:
            raise ServiceError("This strategy has no exit rule of its own", 422)
        kw["on_signal"] = True
    if c.time_exit_bars is not None:
        kw["time_bars"] = int(c.time_exit_bars)
    plan = replace(base, **kw)
    return replace(plan, labels=_labels(plan, c, base))


def candle_low_stop(low: np.ndarray, candles: int) -> np.ndarray:
    """Per signal day, the lowest low of the last ``candles`` bars ending on that day."""
    return pd.DataFrame(low).rolling(candles, min_periods=1).min().to_numpy(float)


def overlay(
    panel: Panel,
    c: Any,
    *,
    target_pct: float | None,
    strategy_has_exit: bool,
) -> Panel:
    """``panel`` with the user's exit choices applied (the panel itself is cached, untouched)."""
    if is_default(c):
        return panel
    base = panel.plan or ExitPlan(
        target_pct=target_pct,
        labels=() if target_pct is None else (f"Sell at +{target_pct:g}% (limit)",),
    )
    plan = build_plan(c, base, strategy_has_exit=strategy_has_exit)
    changes: dict[str, Any] = {"plan": plan}
    if c.stop_mode in ("prev_low", "low_n"):
        if panel.low is None:
            raise ServiceError("Candle-low stops need daily lows, which this panel lacks", 422)
        changes["stop_level"] = candle_low_stop(
            panel.low, 1 if c.stop_mode == "prev_low" else int(c.stop_value)
        )
    elif c.stop_mode != "default":
        changes["stop_level"] = None  # drop the strategy's own level stop (and its buy gate)
    if plan.on_signal and panel.exit_signal is None:
        raise ServiceError("This panel has no exit signal for the chosen exit rule", 422)
    return replace(panel, **changes)
