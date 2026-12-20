from __future__ import annotations

import numpy as np
import pytest
from pydantic import ValidationError

from backtestlab.services.etf_trend_plan import by_symbol, signal_outcome, signal_stats
from backtestlab.services.trend_exit_choice import (
    EXIT_RULES,
    build_plan,
    candle_low_stop,
    is_default,
    panel_key,
)
from backtestlab.services.trend_exits import ExitPlan
from backtestlab.services.trend_options import StrategyChoice


def test_default_choice_changes_nothing() -> None:
    assert is_default(StrategyChoice())
    assert not is_default(StrategyChoice(stop_mode="none"))
    assert not is_default(StrategyChoice(use_target=False))
    assert not is_default(StrategyChoice(time_exit_bars=30))


@pytest.mark.parametrize(
    "bad",
    [
        {"exit_rules": ["nope"]},
        {"exit_rules": ["none", "rsi_overbought"]},
        {"exit_rules": ["ema_cross_down:26:9"]},
        {"stop_mode": "pct"},  # needs a value
        {"stop_mode": "low_n", "stop_value": 1},
        {"stop_mode": "low_n", "stop_value": 5.5},
        {"stop_mode": "wat"},
    ],
)
def test_bad_exit_choice_is_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        StrategyChoice(**bad)


def test_stop_choice_replaces_the_strategy_stop_and_keeps_the_rest() -> None:
    base = ExitPlan(stop_atr=(2.5, 14), trail_atr=(3.0, 14), time_bars=120, on_signal=True)
    plan = build_plan(StrategyChoice(stop_mode="pct", stop_value=7), base, strategy_has_exit=True)
    assert plan.stop_pct == 7
    assert plan.stop_atr is None
    assert plan.trail_atr is None
    assert plan.time_bars == 120
    assert plan.on_signal
    assert any("7% below" in x for x in plan.labels)


def test_exit_rule_and_target_choices() -> None:
    base = ExitPlan(target_pct=5.0)
    c = StrategyChoice(exit_rules=["rsi_bear_div"], use_target=False, stop_mode="prev_low")
    plan = build_plan(c, base, strategy_has_exit=False)
    assert plan.on_signal
    assert plan.target_pct is None
    assert plan.stop_level
    assert EXIT_RULES["rsi_bear_div"].title in " ".join(plan.labels)
    with pytest.raises(Exception, match="no exit rule"):
        build_plan(StrategyChoice(exit_rules=["strategy"]), base, strategy_has_exit=False)


def test_panel_key_only_for_rules_that_need_a_panel() -> None:
    assert panel_key([], own_exit_default=False) == ""
    assert panel_key(["none"], own_exit_default=False) == ""
    assert panel_key(["strategy"], own_exit_default=False) == "strategy"
    assert panel_key(["strategy"], own_exit_default=True) == ""
    assert panel_key(["rsi_bear_div"], own_exit_default=True) == "rsi_bear_div"


def test_candle_low_stop_uses_only_bars_up_to_the_signal_day() -> None:
    low = np.array([[10.0], [9.0], [11.0], [12.0]])
    assert candle_low_stop(low, 1).ravel().tolist() == [10, 9, 11, 12]  # previous candle
    assert candle_low_stop(low, 3).ravel().tolist() == [10, 9, 9, 9]
    changed = low.copy()
    changed[3] = 1.0  # a later bar never moves an earlier day's level
    assert candle_low_stop(changed, 3).ravel()[:3].tolist() == [10, 9, 9]


def _row(status: str, taken: bool = True, **kw: object) -> dict[str, object]:
    return {
        "symbol": "AAA",
        "asset_class": "IT",
        "signal_date": "2024-01-01",
        "taken": taken,
        "status": status,
        "pnl": kw.get("pnl"),
        "pnl_pct": kw.get("pnl_pct"),
        "days_held": 3,
        "entry_date": kw.get("entry_date", "2024-01-02"),
        "entry_price": 100.0,
        "exit_date": kw.get("exit_date", "2024-01-05"),
        "exit_price": 105.0,
        "exit_reason": "Stop-loss hit",
        "reason": kw.get("reason", ""),
    }


def test_signal_outcome_and_signal_list() -> None:
    win = _row("WIN", pnl=500, pnl_pct=5.0)
    loss = _row("LOSS", pnl=-300, pnl_pct=-3.0)
    open_ = _row("OPEN", pnl=10, pnl_pct=0.1, exit_date=None)
    miss_win = _row("MISSED", False, pnl_pct=4.0, reason="All slots full")
    miss_loss = _row("MISSED", False, pnl_pct=-2.0, reason="All slots full")
    no_fill = _row("MISSED", False, entry_date=None, exit_date=None)
    assert [signal_outcome(r) for r in (win, loss, open_, miss_win, miss_loss, no_fill)] == [
        "WIN",
        "LOSS",
        "OPEN",
        "WIN",
        "LOSS",
        "NO_ENTRY",
    ]
    rows = [win, loss, open_, miss_win, miss_loss, no_fill]
    (row,) = by_symbol(rows)
    assert (row["signals"], row["wins"], row["losses"], row["open"], row["no_entry"]) == (
        6,
        2,
        2,
        1,
        1,
    )
    assert row["win_rate_pct"] == 50.0
    assert row["avg_win_pct"] == 4.5  # (5 + 4) / 2
    assert row["avg_loss_pct"] == -2.5  # (-3 + -2) / 2
    assert [s["outcome"] for s in row["signal_list"]] == [
        "WIN",
        "LOSS",
        "OPEN",
        "WIN",
        "LOSS",
        "NO_ENTRY",
    ]
    assert "taken" not in row["signal_list"][0]
    assert signal_stats(rows)["avg_win_pct"] == 4.5


def test_exit_signals_are_ored_with_a_custom_ema_cross() -> None:
    from backtestlab.services.trend_exit_choice import apply_rule, panel_key
    from backtestlab.services.trend_options import build_strategy

    tokens = ["rsi_overbought", "ema_cross_down:9:21"]
    key = panel_key(tokens, own_exit_default=True)
    assert key == "ema_cross_down:9:21,rsi_overbought"
    strategy = apply_rule(build_strategy("etf_income", {}), key)
    text = strategy.texts["exit_long"]
    assert " or " in text
    assert "EMA(9, close), EMA(21, close)" in text
    assert "RSI(14) > 70" in text
    base = ExitPlan(target_pct=5.0)
    plan = build_plan(StrategyChoice(exit_rules=tokens), base, strategy_has_exit=False)
    assert plan.on_signal
    assert "RSI(14) above 70 or EMA 9 crosses below EMA 21" in " ".join(plan.labels)


def test_target_and_stop_percent_bracket_the_buy() -> None:
    base = ExitPlan(target_atr=(3.0, 14), target_pct=None, stop_atr=(2.0, 14))
    c = StrategyChoice(exit_target_pct=10, stop_mode="pct", stop_value=5)
    plan = build_plan(c, base, strategy_has_exit=False)
    assert plan.target_pct == 10
    assert plan.target_atr is None
    assert plan.stop_pct == 5
    assert plan.stop_atr is None
    assert any("+10%" in x for x in plan.labels)
    assert any("5% below" in x for x in plan.labels)
    with pytest.raises(ValidationError):
        StrategyChoice(exit_target_pct=0)
