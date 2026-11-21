"""Builds the timeframes Kite does not serve: 4H from 60minute bars, 1W / 1M from daily bars.

* **4H** buckets are anchored to the NSE session open, not clock hours. With the default
  ``h4_bucket_starts: [09:15, 13:15]`` a regular session has two bars: 09:15-13:15 (four 1H
  bars) and 13:15-15:30 (three 1H bars, incl. the 15:15 partial). Special sessions at other
  hours (Muhurat) are bucketed from the session's first bar, four 1H bars per 4H bar.
* **1W** is Monday-Sunday (so a Saturday/Sunday special session joins its week); **1M** is the
  calendar month. Both are labelled by their first trading day (Kite's start-time convention)
  and end at the close of the period's *last scheduled* trading day per the holiday calendar,
  so a week or month still in progress is never treated as closed.

Aggregation: open=first, high=max, low=min, close=last, volume=sum, oi=last.

Resampled series are cached as Parquet under ``{series_dir}/_resampled/{tf}.parquet`` and in the
``resampled_series`` table. A cache entry is valid only while its fingerprint (base series
update time / rows / last bar / adjustment, timeframe config, holiday calendar, resampler
version) still matches, so rewriting or back-adjusting the base data rebuilds it.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Hashable
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from backtestlab.core.market import IST, SESSION_CLOSE, SESSION_OPEN
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar, load_calendar
from backtestlab.data.quality import QualityIssue, Severity
from backtestlab.data.store import BAR_COLUMNS, ID_COLUMNS, ParquetStore
from backtestlab.data.timeframes import (
    KITE_H1_STARTS,
    H1LastBar,
    TimeframeConfig,
    add_native_bounds,
    load_d1,
    load_h1,
    load_timeframe_config,
)
from backtestlab.data.timeutil import as_ist, ist_index, now_ist

RESAMPLER_VERSION = "1"

AGGREGATION: dict[str, str] = {
    "open": "first",
    "high": "max",
    "low": "min",
    "close": "last",
    "volume": "sum",
    "oi": "last",
}

RESAMPLED: frozenset[Timeframe] = frozenset({Timeframe.H4, Timeframe.W1, Timeframe.MN1})


def _minute(t: time) -> int:
    return t.hour * 60 + t.minute


def _ts(d: date, minute: float) -> pd.Timestamp:
    return pd.Timestamp(datetime.combine(d, time(0, 0), tzinfo=IST)) + pd.Timedelta(minutes=minute)


def _at(d: date, t: time) -> pd.Timestamp:
    return pd.Timestamp(datetime.combine(d, t, tzinfo=IST)).as_unit("ns")


def _aggregate(df: pd.DataFrame, keys: np.ndarray) -> pd.DataFrame:
    cols = {c: f for c, f in AGGREGATION.items() if c in df.columns}
    grouped = df[list(cols)].groupby(keys, sort=True)
    return grouped.agg(cols)


def _empty_like(df: pd.DataFrame) -> pd.DataFrame:
    out = df.iloc[0:0].copy()
    if "bar_start" not in out.columns:
        out["bar_start"] = pd.DatetimeIndex([], tz=IST)
        out["bar_end"] = pd.DatetimeIndex([], tz=IST)
    return out


# --------------------------------------------------------------------------- 4H


def h4_buckets(
    h1: pd.DataFrame, config: TimeframeConfig, calendar: TradingCalendar
) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    """For each 1H bar, the start and end of the 4H bar it belongs to.

    ``h1`` needs a ``bar_end`` column (see :func:`~backtestlab.data.timeframes.load_h1`).
    """
    idx = pd.DatetimeIndex(h1.index).as_unit("ns")
    mins = np.asarray(idx.hour * 60 + idx.minute, dtype=float)
    ends = pd.DatetimeIndex(h1["bar_end"]).as_unit("ns")
    starts_out = np.empty(len(idx), dtype="int64")
    ends_out = np.empty(len(idx), dtype="int64")
    bucket_min = np.array([_minute(t) for t in config.h4_bucket_starts], dtype=float)
    open_min, close_min = _minute(SESSION_OPEN), _minute(SESSION_CLOSE)
    days = np.asarray(idx.date)
    for d in pd.unique(days):
        rows = np.flatnonzero(days == d)
        m = mins[rows]
        standard = bool(((m >= open_min) & (m < close_min)).all())
        if standard:
            # Regular hours (also a special session held at regular hours).
            k = np.searchsorted(bucket_min, m, side="right") - 1
            b_end = np.append(bucket_min[1:], close_min)[k]
            starts_out[rows] = [_ts(d, x).value for x in bucket_min[k]]
            ends_out[rows] = [_ts(d, x).value for x in b_end]
            continue
        # Non-standard hours: four 1H bars per 4H bar from the session's first bar.
        first = float(m.min())
        k = np.floor((m - first) / 240.0)
        b_start = first + 240.0 * k
        hours = config.special_session_hours.get(d)
        starts_out[rows] = [_ts(d, x).value for x in b_start]
        if hours is not None:
            cap = _minute(hours[1])
            ends_out[rows] = [_ts(d, min(x + 240.0, cap)).value for x in b_start]
        else:
            # Unknown close: the bucket ends with its last 1H bar.
            row_ends = ends[rows].asi8
            for kk in np.unique(k):
                sel = k == kk
                ends_out[rows[sel]] = row_ends[sel].max()
    tz = idx.tz
    return (
        pd.DatetimeIndex(starts_out, tz="UTC").tz_convert(tz),
        pd.DatetimeIndex(ends_out, tz="UTC").tz_convert(tz),
    )


def resample_h4(
    h1: pd.DataFrame, config: TimeframeConfig, calendar: TradingCalendar
) -> pd.DataFrame:
    """4H bars from 1H bars that carry ``bar_end`` (either ``h1_last_bar`` mode works)."""
    if h1.empty:
        return _empty_like(h1)
    b_start, b_end = h4_buckets(h1, config, calendar)
    keys = b_start.asi8
    out = _aggregate(h1, keys)
    end_by_key = pd.Series(b_end.asi8).groupby(keys).max()
    out.index = pd.DatetimeIndex(out.index.to_numpy(), tz="UTC").tz_convert(IST).as_unit("ns")
    out.index.name = "timestamp"
    out["bar_start"] = pd.DatetimeIndex(out.index)
    out["bar_end"] = pd.DatetimeIndex(end_by_key.to_numpy(), tz="UTC").tz_convert(IST)
    return out


# --------------------------------------------------------------------------- 1W / 1M

_PERIOD_FREQ = {Timeframe.W1: "W-SUN", Timeframe.MN1: "M"}


def resample_calendar_period(
    d1: pd.DataFrame,
    timeframe: Timeframe,
    config: TimeframeConfig,
    calendar: TradingCalendar,
) -> pd.DataFrame:
    """1W (Monday-Sunday) or 1M (calendar month) bars from daily bars.

    Each bar is labelled by its first trading day and ends at the close of the period's last
    scheduled trading day: holidays are skipped, special sessions count, and when the holiday
    calendar does not cover the period the last day present in the data is used.
    """
    if timeframe not in _PERIOD_FREQ:
        raise ValueError(f"{timeframe.value} is not a calendar-period timeframe")
    if d1.empty:
        return _empty_like(d1)
    idx = pd.DatetimeIndex(d1.index).as_unit("ns")
    periods = idx.tz_localize(None).to_period(_PERIOD_FREQ[timeframe])
    keys = periods.asi8
    out = _aggregate(d1, keys)
    first_ts = pd.Series(idx.asi8).groupby(keys).min()
    last_day = pd.Series(idx.date).groupby(keys).max()
    period_of = pd.Series(list(periods)).groupby(keys).first()
    ends = []
    for key in out.index:
        p = period_of[key]
        lo, hi = p.start_time.date(), p.end_time.date()
        last = last_day[key]
        if calendar.covers(lo) and calendar.covers(hi):
            scheduled = calendar.sessions(lo, hi)
            specials = [d for d in calendar.special_sessions if lo <= d <= hi]
            last = max([last, *scheduled, *specials])
        ends.append(_at(last, config.session_close(last, calendar)))
    out.index = pd.DatetimeIndex(first_ts.to_numpy(), tz="UTC").tz_convert(IST).as_unit("ns")
    out.index.name = "timestamp"
    out["bar_start"] = pd.DatetimeIndex(out.index)
    out["bar_end"] = pd.DatetimeIndex(ends).as_unit("ns")
    return out


def resample(
    base: pd.DataFrame,
    timeframe: Timeframe,
    config: TimeframeConfig,
    calendar: TradingCalendar,
) -> pd.DataFrame:
    """Build ``timeframe`` from its base timeframe's bars (which must carry ``bar_end``)."""
    if timeframe is Timeframe.H4:
        return resample_h4(base, config, calendar)
    if timeframe in (Timeframe.W1, Timeframe.MN1):
        return resample_calendar_period(base, timeframe, config, calendar)
    raise ValueError(f"{timeframe.value} is not built by resampling")


# --------------------------------------------------------------------------- cross-checks


def _issue(
    instrument: Instrument,
    tf: Timeframe,
    check: str,
    severity: Severity,
    stamps: pd.Index,
) -> list[QualityIssue]:
    if len(stamps) == 0:
        return []
    sample = tuple(str(s.isoformat()) if hasattr(s, "isoformat") else str(s) for s in stamps[:5])
    return [QualityIssue(instrument.key, tf, check, severity, len(stamps), sample)]


def _mismatch(a: pd.DataFrame, b: pd.DataFrame, cols: list[str], tol: float) -> pd.Index:
    common = a.index.intersection(b.index)
    if len(common) == 0:
        return common
    diff = (a.loc[common, cols] - b.loc[common, cols]).abs() > tol
    return common[diff.any(axis=1).to_numpy()]


def cross_check_h4(
    instrument: Instrument,
    h1: pd.DataFrame,
    h4: pd.DataFrame,
    config: TimeframeConfig,
    calendar: TradingCalendar,
    *,
    tol: float = 1e-6,
) -> list[QualityIssue]:
    """Every 4H bar must equal the aggregate of its 1H bars (OHLCV, exactly)."""
    expected = resample_h4(h1, config, calendar)
    cols = ["open", "high", "low", "close", "volume"]
    issues = _issue(
        instrument, Timeframe.H4, "h4_vs_h1_mismatch", "error", _mismatch(h4, expected, cols, tol)
    )
    missing = expected.index.symmetric_difference(h4.index)
    issues += _issue(instrument, Timeframe.H4, "h4_vs_h1_bar_set", "error", missing)
    return issues


def cross_check_daily(
    instrument: Instrument,
    h1: pd.DataFrame,
    d1: pd.DataFrame,
    calendar: TradingCalendar,
    *,
    price_tol: float = 0.01,
    volume_tol: float = 0.02,
) -> list[QualityIssue]:
    """Daily OHLC vs the aggregate of that day's 1H bars, on days with a full set of 1H bars.

    OHLC differences above ``price_tol`` rupees are flagged; volume only when it differs by
    more than ``volume_tol`` (Kite's daily and intraday volumes can disagree slightly).
    """
    if h1.empty or d1.empty:
        return []
    idx = pd.DatetimeIndex(h1.index)
    days = np.asarray(idx.date)
    counts = pd.Series(1, index=days).groupby(level=0).sum()
    full = {
        d
        for d, n in zip(counts.index, counts.to_numpy(), strict=True)
        if not calendar.is_special(d) and n >= len(KITE_H1_STARTS) - 1  # merged mode has 6
    }
    keep = np.array([d in full for d in days], dtype=bool)
    if not keep.any():
        return []
    agg = _aggregate(h1[keep], days[keep])
    daily = d1.copy()
    daily.index = pd.Index(pd.DatetimeIndex(daily.index).date)
    common = agg.index.intersection(daily.index)
    agg, daily = agg.loc[common], daily.loc[common]
    issues = _issue(
        instrument,
        Timeframe.D1,
        "d1_vs_h1_ohlc",
        "warning",
        _mismatch(daily, agg, ["open", "high", "low", "close"], price_tol),
    )
    vol_d, vol_h = daily["volume"], agg["volume"]
    vd, vh = vol_d.to_numpy(dtype=float), vol_h.to_numpy(dtype=float)
    rel = np.abs(vd - vh) / np.maximum(np.abs(vd), 1.0)
    issues += _issue(
        instrument,
        Timeframe.D1,
        "d1_vs_h1_volume",
        "warning",
        common[rel > volume_tol],
    )
    return issues


# --------------------------------------------------------------------------- cache


class ResampleCache:
    """Resampled series stored beside the native ones, keyed by a base-data fingerprint."""

    def __init__(self, store: ParquetStore) -> None:
        self.store = store

    def path(self, instrument: Instrument, timeframe: Timeframe) -> Path:
        return self.store.series_dir(instrument) / "_resampled" / f"{timeframe.value}.parquet"

    def fingerprint(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        config: TimeframeConfig,
        calendar: TradingCalendar,
    ) -> str | None:
        """``None`` when the base series is not stored."""
        info = self.store.series_info(instrument.key, timeframe.base)
        if info is None:
            return None
        parts = [
            RESAMPLER_VERSION,
            timeframe.value,
            config.fingerprint(),
            calendar.fingerprint(),
            info.updated_at.isoformat() if info.updated_at else "",
            str(info.rows),
            info.last_ts.isoformat() if info.last_ts else "",
            info.adjustment,
            ",".join(info.applied_actions),
        ]
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]

    def get(
        self, instrument: Instrument, timeframe: Timeframe, fingerprint: str
    ) -> pd.DataFrame | None:
        row = self.store.meta.conn.execute(
            "SELECT fingerprint FROM resampled_series WHERE key = ? AND timeframe = ?",
            (instrument.key, timeframe.value),
        ).fetchone()
        path = self.path(instrument, timeframe)
        if row is None or row["fingerprint"] != fingerprint or not path.exists():
            return None
        df: pd.DataFrame = pq.read_table(
            path, columns=["timestamp", "bar_end", *BAR_COLUMNS]
        ).to_pandas()
        df = df.set_index("timestamp")
        df.index = ist_index(df.index)
        df.index.name = "timestamp"
        df.insert(len(df.columns) - 1, "bar_start", pd.DatetimeIndex(df.index))
        df["bar_end"] = ist_index(df["bar_end"])
        df = df[[c for c in [*BAR_COLUMNS, "bar_start", "bar_end"] if c in df.columns]]
        if df["oi"].isna().all():
            df = df.drop(columns="oi")
        return df

    def put(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        df: pd.DataFrame,
        fingerprint: str,
    ) -> None:
        path = self.path(instrument, timeframe)
        path.parent.mkdir(parents=True, exist_ok=True)
        frame = pd.DataFrame(index=pd.DatetimeIndex(df.index, name="timestamp"))
        frame["bar_end"] = df["bar_end"]
        for col in BAR_COLUMNS:
            frame[col] = df[col].astype("float64") if col in df.columns else np.nan
        frame = frame.reset_index()
        frame["exchange"] = instrument.exchange.value
        frame["segment"] = instrument.segment.value
        frame["symbol"] = instrument.tradingsymbol
        frame["timeframe"] = timeframe.value
        table = pa.Table.from_pandas(
            frame[["timestamp", "bar_end", *BAR_COLUMNS, *ID_COLUMNS]], preserve_index=False
        )
        tmp = path.with_suffix(".parquet.tmp")
        pq.write_table(table, tmp, compression="zstd")
        os.replace(tmp, path)
        with self.store.meta.tx() as c:
            c.execute(
                "INSERT INTO resampled_series (key, timeframe, base_timeframe, fingerprint, rows,"
                " built_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (key, timeframe) DO UPDATE SET"
                " base_timeframe = excluded.base_timeframe, fingerprint = excluded.fingerprint,"
                " rows = excluded.rows, built_at = excluded.built_at",
                (
                    instrument.key,
                    timeframe.value,
                    timeframe.base.value,
                    fingerprint,
                    len(df),
                    now_ist().isoformat(),
                ),
            )


# --------------------------------------------------------------------------- loader


class SeriesLoader:
    """Loads any backtest timeframe (1H, 4H, 1D, 1W, 1M) for an instrument from the store.

    Native timeframes are read directly (1H is anchoring-checked); resampled ones come from the
    cache or are built from their full base history, then cached. Every frame has
    ``bar_start`` / ``bar_end`` columns and ``attrs`` recording the settings used.
    """

    def __init__(
        self,
        store: ParquetStore,
        calendar: TradingCalendar | None = None,
        config: TimeframeConfig | None = None,
        *,
        use_cache: bool = True,
    ) -> None:
        self.store = store
        self.calendar = calendar or load_calendar()
        self.config = config or load_timeframe_config()
        self.cache = ResampleCache(store) if use_cache else None
        self.built: list[tuple[str, Timeframe]] = []
        """(instrument key, timeframe) pairs built from scratch, i.e. cache misses."""

    def with_h1_last_bar(self, mode: H1LastBar) -> SeriesLoader:
        """A loader for a run's ``h1_last_bar`` choice (sharing this store and calendar)."""
        cfg = self.config.model_copy(update={"h1_last_bar": mode})
        return SeriesLoader(self.store, self.calendar, cfg, use_cache=self.cache is not None)

    def load(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> pd.DataFrame:
        """Bars whose start lies in ``[start, end]``."""
        df = self._full(instrument, timeframe)
        if start is not None:
            df = df[df.index >= pd.Timestamp(as_ist(start))]
        if end is not None:
            df = df[df.index <= pd.Timestamp(as_ist(end))]
        attrs: dict[Hashable, Any] = {"instrument": instrument.key, "timeframe": timeframe.value}
        attrs.update(self.config.run_settings())
        df.attrs = attrs
        return df

    def _full(self, instrument: Instrument, timeframe: Timeframe) -> pd.DataFrame:
        if timeframe is Timeframe.H1:
            return load_h1(self.store, instrument, self.config, self.calendar)
        if timeframe is Timeframe.D1:
            return load_d1(self.store, instrument, self.config, self.calendar)
        if timeframe in RESAMPLED:
            return self._resampled(instrument, timeframe)
        return add_native_bounds(
            self.store.read(instrument, timeframe), timeframe, self.config, self.calendar
        )

    def _resampled(self, instrument: Instrument, timeframe: Timeframe) -> pd.DataFrame:
        fp = None
        if self.cache is not None:
            fp = self.cache.fingerprint(instrument, timeframe, self.config, self.calendar)
            if fp is not None:
                hit = self.cache.get(instrument, timeframe, fp)
                if hit is not None:
                    return hit
        if timeframe is Timeframe.H4:
            base = load_h1(self.store, instrument, self.config, self.calendar, last_bar="separate")
        else:
            base = load_d1(self.store, instrument, self.config, self.calendar)
        out = resample(base, timeframe, self.config, self.calendar)
        self.built.append((instrument.key, timeframe))
        if self.cache is not None and fp is not None:
            self.cache.put(instrument, timeframe, out, fp)
        return out
