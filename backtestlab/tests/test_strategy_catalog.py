"""The strategy catalogue stays tidy: one strategy per idea, named, grouped and explained.

A copy of a rule with another exit number is a param, not a new strategy (see
``etf_income.target_pct``); retired names live on as ``aliases``.
"""

from __future__ import annotations

from typing import Any

from backtestlab.core import registry
from backtestlab.services import plugins


def _yaml_strategies() -> list[Any]:
    return [
        registry.strategies.get(n)
        for n in registry.strategies.names()
        if getattr(registry.strategies.get(n), "kind", "") == "rules"
    ]


def test_every_rule_strategy_has_title_and_family() -> None:
    for cls in _yaml_strategies():
        assert cls.spec.title, f"{cls.name}: add `title:` (shown in the Plugins page)"
        assert cls.spec.family, f"{cls.name}: add `family:` (the idea it belongs to)"


def test_no_two_strategies_are_the_same_rule() -> None:
    seen: dict[tuple[Any, ...], str] = {}
    for cls in _yaml_strategies():
        s = cls()
        key = (
            tuple(sorted(cls.texts.items())),
            tuple(type(r).__name__ for r in s.exits()),
            s.primary_timeframe(),
        )
        assert key not in seen, (
            f"{cls.name} duplicates {seen[key]}: merge them into one strategy with a param "
            "and list the retired name under `aliases:`"
        )
        seen[key] = cls.name


def test_stock_strategies_declare_a_stop() -> None:
    stocks = [n for n in registry.strategies.names() if n.startswith("stock_")]
    assert stocks
    for n in stocks:
        s = registry.strategies.create(n)
        kinds = {type(r).__name__ for r in s.exits()}
        level_stop = "stop_level" in getattr(s, "values", {})  # stop_loss: {level: ...}
        assert level_stop or kinds & {"AtrStop", "FixedStop", "TrailingStop"}, (
            f"{n}: stocks can gap to zero"
        )


def test_retired_names_are_not_listed_but_resolve() -> None:
    listed = set(registry.strategies.names())
    for old in ("ema_rsi_cross", "etf_ema_rsi_5pct", "etf_ema_rsi_nifty_sma", "etf_ema_rsi_trend"):
        assert old not in listed
        assert old in registry.strategies


def test_plugin_page_lists_what_a_strategy_checks() -> None:
    info = plugins.get_plugin("strategies", "stock_trend_income")
    assert info["title"] == "Stock Trend Income"
    assert info["family"] == "stock_trend_income"
    labels = {i["name"] for i in info["indicators"]}
    assert {"SMA", "EMA", "ATR"} <= labels
    roles = {i["name"]: i["role"] for i in info["indicators"]}
    assert roles["ATR"] == "risk"
    assert {"close", "high", "volume"} <= set(info["inputs"])
    assert {"highest", "average", "pct_change"} <= set(info["helpers"])
    assert info["entry_long"]
    assert info["exit_rule"]
    assert any(e.startswith("AtrStop") for e in info["exits"])
    assert plugins.get_plugin("strategies", "etf_income")["aliases"] == [
        "ema_rsi_cross",
        "etf_ema_rsi_5pct",
        "etf_ema_rsi_nifty_sma",
    ]
