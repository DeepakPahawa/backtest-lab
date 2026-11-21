"""In-memory cache of indicator outputs keyed by (symbol, timeframe, indicator, params hash).

The same RSI(14) on RELIANCE 4H is needed by every strategy and parameter sweep that asks
for it; computing it once per run is enough. Each entry also stores a fingerprint of the bars
it was computed from, so a changed or extended series is recomputed rather than served stale.

    cache = IndicatorCache()
    rsi = cache.compute(RSI.from_config({"length": 14}), bars)  # key from bars.attrs

``symbol`` / ``timeframe`` default to ``bars.attrs["instrument"]`` / ``["timeframe"]`` (set by
``SeriesLoader``). Frames without them are computed but not cached.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

import pandas as pd

from backtestlab.core.bars import REQUIRED_COLUMNS
from backtestlab.core.interfaces import Indicator

CacheKey = tuple[str, str, str, str]
Output = pd.Series | pd.DataFrame


def params_hash(indicator: Indicator[Any]) -> str:
    """Stable hash of an indicator's name, version and params."""
    payload = json.dumps(
        {
            "name": indicator.name,
            "version": indicator.version,
            "params": indicator.params.model_dump(mode="json"),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def bars_fingerprint(bars: pd.DataFrame) -> str:
    """Hash of the index and OHLCV values (any change to the inputs changes it)."""
    cols = [c for c in REQUIRED_COLUMNS if c in bars.columns]
    hashed = pd.util.hash_pandas_object(bars[cols], index=True).to_numpy()
    return hashlib.sha256(hashed.tobytes()).hexdigest()[:24]


@dataclass(slots=True)
class CacheStats:
    hits: int = 0
    misses: int = 0
    stale: int = 0
    """Misses where an entry existed but the bars had changed."""


class IndicatorCache:
    """LRU map ``(symbol, timeframe, indicator, params_hash) -> output``."""

    def __init__(self, max_entries: int = 512) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self.max_entries = max_entries
        self._items: OrderedDict[CacheKey, tuple[str, Output]] = OrderedDict()
        self.stats = CacheStats()

    @staticmethod
    def key(indicator: Indicator[Any], symbol: str, timeframe: str) -> CacheKey:
        return (symbol, timeframe, indicator.name, params_hash(indicator))

    def compute(
        self,
        indicator: Indicator[Any],
        bars: pd.DataFrame,
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
    ) -> Output:
        """``indicator.compute(bars)``, served from the cache when the bars are unchanged."""
        symbol = symbol or bars.attrs.get("instrument")
        timeframe = timeframe or bars.attrs.get("timeframe")
        if not symbol or not timeframe:
            return indicator.compute(bars)
        key = self.key(indicator, str(symbol), str(timeframe))
        fp = bars_fingerprint(bars)
        hit = self._items.get(key)
        if hit is not None and hit[0] == fp:
            self._items.move_to_end(key)
            self.stats.hits += 1
            return hit[1].copy()
        self.stats.misses += 1
        if hit is not None:
            self.stats.stale += 1
        out = indicator.compute(bars)
        self._items[key] = (fp, out.copy())
        self._items.move_to_end(key)
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)
        return out

    def invalidate(self, symbol: str | None = None, timeframe: str | None = None) -> int:
        """Drop entries for a symbol and/or timeframe (all entries if neither); return count."""
        doomed = [
            k
            for k in self._items
            if (symbol is None or k[0] == symbol) and (timeframe is None or k[1] == timeframe)
        ]
        for k in doomed:
            del self._items[k]
        return len(doomed)

    def __contains__(self, key: object) -> bool:
        return key in self._items

    def __len__(self) -> int:
        return len(self._items)
