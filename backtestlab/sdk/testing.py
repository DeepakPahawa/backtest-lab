"""Synthetic market data for strategy tests: Kite-shaped 1H bars on real NSE sessions, with
4H / 1D / 1W / 1M built by the platform's own resampler (so ``bar_end`` and alignment match
production exactly).

    frames = synthetic_frames(Timeframe.H4, (Timeframe.D1, Timeframe.W1))
    result = run_strategy(MyStrategy(), SYNTH, frames)
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, time

import numpy as np
import pandas as pd

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.market import IST
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe

SYNTH = Instrument(
    instrument_token=1, tradingsymbol="SYNTH", exchange=Exchange.NSE, segment=Segment.EQUITY
)


def synthetic_h1(
    start: date = date(2022, 1, 3),
    end: date = date(2024, 12, 31),
    *,
    seed: int = 7,
    base: float = 1000.0,
    drift: float = 0.0,
    vol: float = 0.006,
    cycle_bars: int = 0,
    cycle_amp: float = 0.0,
) -> pd.DataFrame:
    """Random-walk 60minute bars at 09:15..15:15 on every NSE session in ``[start, end]``.

    ``cycle_bars`` / ``cycle_amp`` add a sine wave (as a fraction of price) so trend and
    mean-reversion strategies get swings to trade.
    """
    from backtestlab.data.calendar import load_calendar
    from backtestlab.data.timeframes import KITE_H1_STARTS

    cal = load_calendar()
    stamps = [
        datetime.combine(d, t, tzinfo=IST) for d in cal.sessions(start, end) for t in KITE_H1_STARTS
    ]
    n = len(stamps)
    rng = np.random.default_rng(seed)
    log = np.cumsum(rng.normal(drift, vol, n))
    if cycle_bars and cycle_amp:
        log += cycle_amp * np.sin(2 * np.pi * np.arange(n) / cycle_bars)
    close = base * np.exp(log)
    open_ = np.r_[base, close[:-1]] * (1 + rng.normal(0.0, vol / 8, n))
    hi = np.maximum(open_, close) * (1 + np.abs(rng.normal(0.0, vol / 3, n)))
    lo = np.minimum(open_, close) * (1 - np.abs(rng.normal(0.0, vol / 3, n)))
    volume = rng.integers(50_000, 500_000, n).astype(float)
    idx = pd.DatetimeIndex(stamps).as_unit("ns")
    return pd.DataFrame(
        {
            "open": open_.round(2),
            "high": hi.round(2),
            "low": lo.round(2),
            "close": close.round(2),
            "volume": volume,
        },
        index=idx,
    )


def frames_from_h1(
    h1: pd.DataFrame, timeframes: Iterable[Timeframe], *, instrument: str = SYNTH.key
) -> dict[Timeframe, pd.DataFrame]:
    """``timeframes`` (any of 1H, 4H, 1D, 1W, 1M) built from raw 60minute bars, with
    ``bar_start`` / ``bar_end`` like :class:`~backtestlab.data.resampler.SeriesLoader`."""
    from backtestlab.data.calendar import load_calendar
    from backtestlab.data.resampler import resample
    from backtestlab.data.timeframes import TimeframeConfig, add_native_bounds

    cal, cfg = load_calendar(), TimeframeConfig()
    h1b = add_native_bounds(h1, Timeframe.H1, cfg, cal)
    days = pd.DatetimeIndex(h1.index).date
    d1 = h1.groupby(days).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    d1.index = pd.DatetimeIndex(
        [datetime.combine(d, time(0, 0), tzinfo=IST) for d in d1.index]
    ).as_unit("ns")
    d1b = add_native_bounds(d1, Timeframe.D1, cfg, cal)
    out: dict[Timeframe, pd.DataFrame] = {}
    for tf in timeframes:
        if tf is Timeframe.H1:
            f = h1b
        elif tf is Timeframe.H4:
            f = resample(h1b, tf, cfg, cal)
        elif tf is Timeframe.D1:
            f = d1b
        elif tf in (Timeframe.W1, Timeframe.MN1):
            f = resample(d1b, tf, cfg, cal)
        else:
            raise ValueError(f"No synthetic {tf.value} bars (use 1H, 4H, 1D, 1W or 1M)")
        f = f.copy()
        f.attrs = {"instrument": instrument, "timeframe": tf.value}
        out[tf] = f
    return out


def synthetic_frames(
    primary: Timeframe = Timeframe.D1,
    confirm: Iterable[Timeframe] = (),
    **kwargs: object,
) -> dict[Timeframe, pd.DataFrame]:
    """Primary + confirm timeframe frames from one synthetic 1H series (kwargs go to
    :func:`synthetic_h1`)."""
    h1 = synthetic_h1(**kwargs)  # type: ignore[arg-type]
    return frames_from_h1(h1, (primary, *confirm))


__all__ = ["SYNTH", "frames_from_h1", "synthetic_frames", "synthetic_h1"]


def daily_from_h1(h1: pd.DataFrame) -> pd.DataFrame:
    """Kite-style daily bars (midnight labels) aggregating each day's 60minute bars."""
    days = pd.DatetimeIndex(h1.index).date
    out = h1.groupby(days).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    out.index = pd.DatetimeIndex(
        [datetime.combine(d, time(0, 0), tzinfo=IST) for d in out.index]
    ).as_unit("ns")
    return out
