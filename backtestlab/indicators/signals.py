"""Vectorised signal helpers over indicator series.

Every function returns a boolean Series aligned to ``a`` (``slope`` returns floats). ``b``
may be another Series (aligned on index) or a constant level. Comparisons involving NaN are
False, so nothing fires during warm-up. All helpers are causal: bar t uses bars <= t only.

    rsi = RSI.from_config({"length": 14}).compute(bars)
    entries = crossover(rsi, 30)
    trend_up = above(bars["close"], EMA.from_config({"length": 200}).compute(bars))
"""

from __future__ import annotations

import pandas as pd

Operand = pd.Series | float | int


def _prev(b: Operand) -> Operand:
    return b.shift(1) if isinstance(b, pd.Series) else b


def above(a: pd.Series, b: Operand) -> pd.Series:
    """``a > b`` on each bar."""
    return (a > b).fillna(False).astype(bool)


def below(a: pd.Series, b: Operand) -> pd.Series:
    """``a < b`` on each bar."""
    return (a < b).fillna(False).astype(bool)


def crossover(a: pd.Series, b: Operand) -> pd.Series:
    """True on the bar where ``a`` moves from ``<= b`` to ``> b``."""
    return above(a, b) & (a.shift(1) <= _prev(b)).fillna(False).astype(bool)


def crossunder(a: pd.Series, b: Operand) -> pd.Series:
    """True on the bar where ``a`` moves from ``>= b`` to ``< b``."""
    return below(a, b) & (a.shift(1) >= _prev(b)).fillna(False).astype(bool)


def slope(a: pd.Series, n: int = 1) -> pd.Series:
    """Average change per bar over the last ``n`` bars: ``(a[t] - a[t-n]) / n``."""
    if n < 1:
        raise ValueError("slope needs n >= 1")
    return (a - a.shift(n)) / n


def rising(a: pd.Series, n: int = 1) -> pd.Series:
    """True when ``a`` rose on each of the last ``n`` bars (``a[t] > a[t-1] > ... > a[t-n]``)."""
    if n < 1:
        raise ValueError("rising needs n >= 1")
    up = (a.diff() > 0).astype(float)
    return (up.rolling(n, min_periods=n).sum() == n).astype(bool)


def falling(a: pd.Series, n: int = 1) -> pd.Series:
    """True when ``a`` fell on each of the last ``n`` bars."""
    if n < 1:
        raise ValueError("falling needs n >= 1")
    down = (a.diff() < 0).astype(float)
    return (down.rolling(n, min_periods=n).sum() == n).astype(bool)


__all__ = ["above", "below", "crossover", "crossunder", "falling", "rising", "slope"]
