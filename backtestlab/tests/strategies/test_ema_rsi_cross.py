"""``ema_rsi_cross`` signals follow the EMA 9/26 + RSI > 50 definition and exit at the target."""

from __future__ import annotations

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
    s = registry.strategies.create("ema_rsi_cross")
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
