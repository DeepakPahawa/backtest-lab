from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backtestlab.indicators.rsi import RSI
from backtestlab.indicators.signals import (
    above,
    below,
    crossover,
    crossunder,
    falling,
    rising,
    slope,
)

A = pd.Series([np.nan, 1.0, 2.0, 3.0, 2.0, 1.0, 2.0])
B = pd.Series([2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0])


def as_list(s: pd.Series) -> list[bool]:
    return [bool(v) for v in s]


def test_crossover_and_crossunder() -> None:
    assert as_list(crossover(A, B)) == [False, False, False, True, False, False, False]
    assert as_list(crossunder(A, B)) == [False, False, False, False, False, True, False]
    # Against a constant level, and a touch then cross counts from <= / >=.
    assert as_list(crossover(A, 2)) == as_list(crossover(A, B))
    assert as_list(crossunder(A, 2.5)) == [False, False, False, False, True, False, False]


def test_crossover_of_two_series() -> None:
    fast = pd.Series([1.0, 2.0, 3.0, 2.0])
    slow = pd.Series([2.0, 2.0, 2.5, 2.5])
    assert as_list(crossover(fast, slow)) == [False, False, True, False]
    assert as_list(crossunder(fast, slow)) == [False, False, False, True]


def test_above_below_nan_is_false() -> None:
    assert as_list(above(A, 1.5)) == [False, False, True, True, True, False, True]
    assert as_list(below(A, 1.5)) == [False, True, False, False, False, True, False]
    assert above(A, B).dtype == bool


def test_slope_rising_falling() -> None:
    s = pd.Series([1.0, 2.0, 4.0, 7.0, 6.0])
    assert slope(s).tolist()[1:] == [1.0, 2.0, 3.0, -1.0]
    assert slope(s, 2).iloc[3] == pytest.approx(2.5)
    assert as_list(rising(s, 3)) == [False, False, False, True, False]
    assert as_list(rising(s, 1)) == [False, True, True, True, False]
    assert as_list(falling(s, 1)) == [False, False, False, False, True]
    with pytest.raises(ValueError, match="n >= 1"):
        rising(s, 0)


def test_rsi_level_helpers() -> None:
    rsi = pd.Series([25.0, 35.0, 75.0, 65.0])
    ind = RSI.from_config({"overbought": 70, "oversold": 30})
    assert as_list(ind.oversold(rsi)) == [True, False, False, False]
    assert as_list(ind.overbought(rsi)) == [False, False, True, False]
    assert as_list(ind.exits_oversold(rsi)) == [False, True, False, False]
    assert as_list(ind.exits_overbought(rsi)) == [False, False, False, True]
    with pytest.raises(ValueError, match="not set"):
        RSI.from_config({"overbought": None}).overbought(rsi)
    with pytest.raises(ValueError, match="below overbought"):
        RSI.from_config({"overbought": 30, "oversold": 70})
