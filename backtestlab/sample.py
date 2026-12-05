"""Demo data so a fresh install is usable before (or without) a Kite login.

``backtestlab sample load`` writes synthetic 1H and 1D bars for the NIFTY 50 constituents
(random walks with a cycle, on real NSE sessions) into the candle store, marked
``source="sample"``. They are NOT market data: results on them mean nothing about real
performance. A real ``data fetch`` of a symbol replaces its sample series.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass
from datetime import date

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.store import SAMPLE_SOURCE, ParquetStore
from backtestlab.sdk.testing import daily_from_h1, synthetic_h1

SAMPLE_START = date(2022, 1, 3)
SAMPLE_END = date(2024, 12, 31)
DEMO_STRATEGIES: tuple[str, ...] = ("sma_crossover", "rsi_mean_reversion", "buy_and_hold")
TOKEN_BASE = 9_000_000


@dataclass(frozen=True)
class SampleReport:
    loaded: int
    skipped_real: list[str]
    bars_1h: int
    bars_1d: int


def sample_instrument(symbol: str) -> Instrument:
    """A stand-in instrument; the token is derived from the symbol (never a real Kite token)."""
    token = TOKEN_BASE + zlib.crc32(symbol.encode()) % 900_000
    return Instrument(
        instrument_token=token,
        tradingsymbol=symbol,
        exchange=Exchange.NSE,
        segment=Segment.EQUITY,
    )


def load_sample(
    store: ParquetStore,
    symbols: list[str],
    *,
    start: date = SAMPLE_START,
    end: date = SAMPLE_END,
) -> SampleReport:
    """Write sample 1H + 1D bars for ``symbols``. Series already holding real data are kept."""
    loaded, skipped, n_h1, n_d1 = 0, [], 0, 0
    for symbol in symbols:
        inst = sample_instrument(symbol)
        existing = [store.series_info(inst.key, tf) for tf in (Timeframe.H1, Timeframe.D1)]
        if any(i is not None and i.source != SAMPLE_SOURCE for i in existing):
            skipped.append(symbol)
            continue
        seed = zlib.crc32(symbol.encode())
        h1 = synthetic_h1(
            start,
            end,
            seed=seed,
            base=200.0 + seed % 3000,
            drift=0.00002,
            vol=0.005,
            cycle_bars=250 + seed % 250,
            cycle_amp=0.12,
        )
        d1 = daily_from_h1(h1)
        n_h1 += store.write(inst, Timeframe.H1, h1, source=SAMPLE_SOURCE)
        n_d1 += store.write(inst, Timeframe.D1, d1, source=SAMPLE_SOURCE)
        loaded += 1
    return SampleReport(loaded, skipped, n_h1, n_d1)


def clear_sample(store: ParquetStore) -> int:
    """Remove every sample series; returns how many were removed."""
    n = 0
    for info in store.list_series(source=SAMPLE_SOURCE):
        store.drop_series(info.instrument, info.timeframe)
        n += 1
    return n
