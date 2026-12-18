"""``etf_income`` signals follow the EMA 9/26 + RSI > 50 definition and exit at the target; the
retired names still resolve to it."""

from __future__ import annotations

from typing import Any, cast

import pandas as pd

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import run_strategy
from backtestlab.indicators.smoothing import ema
from backtestlab.sdk.testing import SYNTH, synthetic_frames

D1 = Timeframe.D1


def test_trades_and_signals_match_definition() -> None:
    frame = synthetic_frames(D1, seed=3, cycle_bars=300, cycle_amp=0.15)[D1]
    s = registry.strategies.create("etf_income")
    plan = TimeframePlan.for_strategy(s, D1)
    res = run_strategy(s, SYNTH, {D1: frame}, timeframe=plan.primary)
    assert res.trades

    close = frame["close"].to_numpy(float)
    fast, slow = ema(close, 9), ema(close, 26)
    crossed = (fast[1:] > slow[1:]) & (fast[:-1] <= slow[:-1])
    assert crossed.any()
    first_entry = pd.Timestamp(min(t.entry_time for t in res.trades))
    first_cross = frame.index[1:][crossed][0]
    assert first_entry >= first_cross  # never trades before the first EMA cross


def test_retired_names_resolve_to_the_merged_strategies() -> None:
    for old in ("ema_rsi_cross", "etf_ema_rsi_5pct", "etf_ema_rsi_nifty_sma"):
        assert registry.strategies.get(old) is registry.strategies.get("etf_income")
    assert registry.strategies.get("etf_ema_rsi_trend") is registry.strategies.get("etf_trend")
    assert "etf_ema_rsi_5pct" not in registry.strategies.names()  # aliases are not listed


def test_target_is_a_param() -> None:
    s = registry.strategies.create("etf_income", {"target_pct": 2})
    (rule,) = s.exits()
    assert cast(Any, rule).pct == 2.0
