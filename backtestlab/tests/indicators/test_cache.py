from __future__ import annotations

import pandas as pd
import pytest

from backtestlab.core.interfaces import IndicatorRequirement
from backtestlab.engine.mtf import compute_indicators
from backtestlab.indicators.cache import IndicatorCache, params_hash
from backtestlab.indicators.rsi import RSI
from backtestlab.indicators.sma import SMA
from backtestlab.tests.conftest import make_bars


def tagged(n: int = 40, symbol: str = "NSE:RELIANCE", tf: str = "4H") -> pd.DataFrame:
    bars = make_bars(n)
    bars.attrs = {"instrument": symbol, "timeframe": tf}
    return bars


def test_hit_miss_and_key() -> None:
    cache = IndicatorCache()
    bars = tagged()
    rsi = RSI.from_config({"length": 14})
    first = cache.compute(rsi, bars)
    second = cache.compute(RSI.from_config({"length": 14}), bars)
    assert isinstance(first, pd.Series)
    assert isinstance(second, pd.Series)
    pd.testing.assert_series_equal(first, second)
    assert (cache.stats.hits, cache.stats.misses) == (1, 1)
    assert ("NSE:RELIANCE", "4H", "rsi", params_hash(rsi)) in cache
    second.iloc[-1] = -1.0  # callers get copies
    assert cache.compute(rsi, bars).iloc[-1] != -1.0


def test_key_separates_symbol_timeframe_params() -> None:
    cache = IndicatorCache()
    cache.compute(RSI.from_config({"length": 14}), tagged())
    cache.compute(RSI.from_config({"length": 7}), tagged())
    cache.compute(RSI.from_config({"length": 14, "source": "hlc3"}), tagged())
    cache.compute(RSI.from_config({"length": 14}), tagged(symbol="NSE:TCS"))
    cache.compute(RSI.from_config({"length": 14}), tagged(tf="1D"))
    cache.compute(SMA.from_config({"length": 14}), tagged())
    assert len(cache) == 6
    assert cache.stats.hits == 0
    assert params_hash(RSI.from_config({"length": 14})) != params_hash(
        SMA.from_config({"length": 14})
    )


def test_changed_bars_are_recomputed() -> None:
    cache = IndicatorCache()
    rsi = RSI.from_config({"length": 5})
    cache.compute(rsi, tagged(40))
    longer = cache.compute(rsi, tagged(41))
    assert len(longer) == 41
    assert cache.stats.stale == 1
    edited = tagged(40)
    edited["close"] = edited["close"] + ([0.0] * 39 + [0.5])
    cache.compute(rsi, edited)
    assert cache.stats.stale == 2
    assert len(cache) == 1


def test_untagged_frames_are_not_cached() -> None:
    cache = IndicatorCache()
    cache.compute(RSI(), make_bars(30))
    assert len(cache) == 0
    cache.compute(RSI(), make_bars(30), symbol="X", timeframe="1H")
    assert len(cache) == 1


def test_lru_eviction_and_invalidate() -> None:
    cache = IndicatorCache(max_entries=2)
    for n in (3, 4, 5):
        cache.compute(SMA.from_config({"length": n}), tagged())
    assert len(cache) == 2
    assert cache.invalidate(symbol="NSE:RELIANCE") == 2
    with pytest.raises(ValueError, match="max_entries"):
        IndicatorCache(0)


def test_compute_indicators_uses_cache() -> None:
    cache = IndicatorCache()
    reqs = (IndicatorRequirement("rsi", {"length": 14}),)
    a = compute_indicators(tagged(), reqs, cache)
    b = compute_indicators(tagged(), reqs, cache)
    pd.testing.assert_frame_equal(a, b)
    assert cache.stats.hits == 1
