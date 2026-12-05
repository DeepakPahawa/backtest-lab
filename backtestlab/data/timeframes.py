"""Native timeframes (1H, 1D): loading, Kite anchoring checks and bar start/end times.

Kite labels every candle by its START time. Its ``60minute`` bars are anchored to the NSE
session open, not to clock hours::

    09:15 10:15 11:15 12:15 13:15 14:15 15:15      (15:15-15:30 is only 15 minutes)

:func:`check_h1_anchoring` fails loudly if stored hourly bars ever sit anywhere else; bars are
never shifted to make them fit.

Every frame handed to the engine carries two extra columns:

* ``bar_start`` - the Kite label (equal to the index);
* ``bar_end``   - when the bar is complete: ``start + duration``, capped at the session close
  (so the 15:15 bar ends at 15:30). Daily bars end at that day's close. All multi-timeframe
  alignment uses ``bar_end``.

Settings live in ``data/config/timeframes.yaml`` (override with ``DATA_DIR/timeframes.yaml``).
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, time
from functools import lru_cache
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backtestlab.core.market import IST, SESSION_CLOSE, SESSION_OPEN
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar
from backtestlab.data.store import ParquetStore

BUNDLED_CONFIG = Path(__file__).parent / "config" / "timeframes.yaml"

KITE_H1_STARTS: tuple[time, ...] = tuple(time(h, 15) for h in range(9, 16))
"""Where Kite's 60minute bars start on a regular session."""

H1LastBar = Literal["separate", "merge"]
END_OF_DAY = time(23, 59, 59)
"""Close assumed for a special session with no configured hours (never too early)."""


class H1AnchorError(ValueError):
    """Stored 60minute bars are not on Kite's 09:15-anchored grid."""


class TimeframeConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    h1_last_bar: H1LastBar = "separate"
    """``separate``: 15:15-15:30 is its own bar; ``merge``: folded into the 14:15 bar."""
    h4_bucket_starts: tuple[time, ...] = (time(9, 15), time(13, 15))
    special_session_hours: dict[date, tuple[time, time]] = Field(default_factory=dict)

    @field_validator("h4_bucket_starts")
    @classmethod
    def _check_buckets(cls, v: tuple[time, ...]) -> tuple[time, ...]:
        if not v:
            raise ValueError("h4_bucket_starts is empty")
        if list(v) != sorted(set(v)):
            raise ValueError("h4_bucket_starts must be strictly increasing")
        if v[0] != SESSION_OPEN:
            raise ValueError(f"the first 4H bucket must start at the session open {SESSION_OPEN}")
        off_grid = [t for t in v if t not in KITE_H1_STARTS]
        if off_grid:
            raise ValueError(
                f"4H buckets must start on a 1H bar start ({', '.join(map(str, KITE_H1_STARTS))});"
                f" got {', '.join(map(str, off_grid))}"
            )
        return v

    @model_validator(mode="after")
    def _check_special_hours(self) -> TimeframeConfig:
        for d, (lo, hi) in self.special_session_hours.items():
            if hi <= lo:
                raise ValueError(f"special_session_hours[{d}]: close {hi} is not after open {lo}")
        return self

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:16]

    def run_settings(self) -> dict[str, str | list[str]]:
        """What a backtest run records about how its bars were built."""
        return {
            "h1_last_bar": self.h1_last_bar,
            "h4_bucket_starts": [t.strftime("%H:%M") for t in self.h4_bucket_starts],
            "timeframe_config": self.fingerprint(),
        }

    def session_close(self, d: date, calendar: TradingCalendar) -> time:
        """When the session on ``d`` ends (``END_OF_DAY`` for a special session of unknown
        hours, so nothing derived from it is treated as closed too early)."""
        if calendar.is_special(d):
            hours = self.special_session_hours.get(d)
            return hours[1] if hours else END_OF_DAY
        return SESSION_CLOSE


def load_timeframe_config(path: str | Path | None = None) -> TimeframeConfig:
    return _load(str(Path(path) if path else BUNDLED_CONFIG))


@lru_cache(maxsize=4)
def _load(path: str) -> TimeframeConfig:
    data = yaml.safe_load(Path(path).read_text()) or {}
    hours = {
        (d if isinstance(d, date) else date.fromisoformat(str(d))): tuple(v)
        for d, v in (data.get("special_session_hours") or {}).items()
    }
    data["special_session_hours"] = hours
    return TimeframeConfig.model_validate(data)


# --------------------------------------------------------------------------- anchoring


def _minutes_of_day(idx: pd.DatetimeIndex) -> np.ndarray:
    return np.asarray(idx.hour * 60 + idx.minute + idx.second / 60.0, dtype=float)


def check_h1_anchoring(df: pd.DataFrame, calendar: TradingCalendar) -> None:
    """Raise :class:`H1AnchorError` unless every 60minute bar is where Kite puts it.

    Regular sessions: bars start at 09:15, 10:15, ..., 15:15 exactly. Special sessions
    (Muhurat etc. run at other hours): bars sit on a 60-minute grid from that session's first
    bar.
    """
    if df.empty:
        return
    idx = pd.DatetimeIndex(df.index)
    mins = _minutes_of_day(idx)
    days = pd.Series(idx.date, index=range(len(idx)))
    special = days.map(calendar.is_special).to_numpy(dtype=bool)
    open_min = SESSION_OPEN.hour * 60 + SESSION_OPEN.minute
    last_min = KITE_H1_STARTS[-1].hour * 60 + KITE_H1_STARTS[-1].minute
    regular_bad = ~special & (((mins - open_min) % 60 != 0) | (mins < open_min) | (mins > last_min))
    first_of_day = pd.Series(mins).groupby(days).transform("min").to_numpy()
    special_bad = special & ((mins - first_of_day) % 60 != 0)
    bad = regular_bad | special_bad
    if bad.any():
        sample = ", ".join(t.isoformat() for t in idx[bad][:5])
        raise H1AnchorError(
            f"{int(bad.sum())} 60minute bar(s) are not on Kite's session-anchored grid "
            f"(09:15, 10:15, ..., 15:15), e.g. {sample}. Kite's alignment may have changed: "
            "check the raw data before using it. Bars are never shifted automatically."
        )


# --------------------------------------------------------------------------- bar bounds


def _at(d: date, t: time) -> pd.Timestamp:
    return pd.Timestamp(datetime.combine(d, t, tzinfo=IST))


def session_closes(
    index: pd.DatetimeIndex, config: TimeframeConfig, calendar: TradingCalendar
) -> pd.DatetimeIndex:
    """The session close of each timestamp's date, vectorised: the regular close for every
    day, then the (few) special sessions overridden one by one."""
    index = index.as_unit("ns")
    regular = pd.Timedelta(hours=SESSION_CLOSE.hour, minutes=SESSION_CLOSE.minute)
    closes = index.normalize() + regular
    specials = calendar.special_sessions
    if specials:
        days = index.date
        hit = np.fromiter((d in specials for d in days), dtype=bool, count=len(days))
        if hit.any():
            values = closes.asi8.copy()
            for k in np.flatnonzero(hit):
                d = days[k]
                values[k] = _at(d, config.session_close(d, calendar)).as_unit("ns").value
            closes = pd.DatetimeIndex(pd.to_datetime(values, utc=True)).tz_convert(index.tz)
    return closes.as_unit("ns")


def intraday_bar_end(
    index: pd.DatetimeIndex, minutes: int, config: TimeframeConfig, calendar: TradingCalendar
) -> pd.DatetimeIndex:
    """``start + minutes``, capped at the session close of the bar's day."""
    index = index.as_unit("ns")
    ends = index + pd.Timedelta(minutes=minutes)
    closes = session_closes(index, config, calendar)
    out = np.minimum(ends.asi8, closes.asi8)
    return pd.DatetimeIndex(pd.to_datetime(out, utc=True)).tz_convert(index.tz)


def daily_bar_end(
    index: pd.DatetimeIndex, config: TimeframeConfig, calendar: TradingCalendar
) -> pd.DatetimeIndex:
    """The session close of each bar's date."""
    return session_closes(index, config, calendar)


def with_bounds(df: pd.DataFrame, bar_end: pd.DatetimeIndex) -> pd.DataFrame:
    out = df.copy()
    out.index = pd.DatetimeIndex(out.index).as_unit("ns")
    out["bar_start"] = pd.DatetimeIndex(out.index)
    out["bar_end"] = bar_end
    return out


def add_native_bounds(
    df: pd.DataFrame, timeframe: Timeframe, config: TimeframeConfig, calendar: TradingCalendar
) -> pd.DataFrame:
    idx = pd.DatetimeIndex(df.index)
    if timeframe.is_intraday:
        return with_bounds(df, intraday_bar_end(idx, timeframe.minutes, config, calendar))
    if timeframe is Timeframe.D1:
        return with_bounds(df, daily_bar_end(idx, config, calendar))
    raise ValueError(f"{timeframe.value} is not a native timeframe")


# --------------------------------------------------------------------------- H1 last bar


def merge_last_h1_bar(h1: pd.DataFrame, calendar: TradingCalendar) -> pd.DataFrame:
    """Fold each regular session's 15:15-15:30 bar into its 14:15 bar (``h1_last_bar: merge``).

    ``h1`` must carry ``bar_start`` / ``bar_end``. A 15:15 bar whose 14:15 bar is missing is
    left as it is.
    """
    idx = pd.DatetimeIndex(h1.index)
    t = idx.time
    days = idx.date
    special = np.array([calendar.is_special(d) for d in days], dtype=bool)
    last = (t == KITE_H1_STARTS[-1]) & ~special
    prev_ts = idx - pd.Timedelta(hours=1)
    has_prev = np.asarray(prev_ts.isin(idx), dtype=bool)
    fold = last & has_prev
    if not fold.any():
        return h1
    out = h1.copy()
    for ts, prev in zip(idx[fold], prev_ts[fold], strict=True):
        a, b = out.loc[prev], out.loc[ts]
        out.loc[prev, "high"] = max(a["high"], b["high"])
        out.loc[prev, "low"] = min(a["low"], b["low"])
        out.loc[prev, "close"] = b["close"]
        out.loc[prev, "volume"] = a["volume"] + b["volume"]
        if "oi" in out.columns and not pd.isna(b["oi"]):
            out.loc[prev, "oi"] = b["oi"]
        out.loc[prev, "bar_end"] = b["bar_end"]
    result: pd.DataFrame = out.drop(index=idx[fold])
    return result


# --------------------------------------------------------------------------- loading


def load_h1(
    store: ParquetStore,
    instrument: Instrument,
    config: TimeframeConfig,
    calendar: TradingCalendar,
    *,
    last_bar: H1LastBar | None = None,
) -> pd.DataFrame:
    """Stored 60minute bars as H1, anchoring-checked, with ``bar_start`` / ``bar_end``.

    ``last_bar`` overrides ``config.h1_last_bar``. The choice is recorded in
    ``frame.attrs["h1_last_bar"]``.
    """
    df = store.read(instrument, Timeframe.H1)
    check_h1_anchoring(df, calendar)
    out = add_native_bounds(df, Timeframe.H1, config, calendar)
    mode = last_bar or config.h1_last_bar
    if mode == "merge":
        out = merge_last_h1_bar(out, calendar)
    out.attrs["h1_last_bar"] = mode
    return out


def load_d1(
    store: ParquetStore,
    instrument: Instrument,
    config: TimeframeConfig,
    calendar: TradingCalendar,
) -> pd.DataFrame:
    """Stored daily bars with ``bar_start`` / ``bar_end``."""
    df: pd.DataFrame = store.read(instrument, Timeframe.D1)
    return add_native_bounds(df, Timeframe.D1, config, calendar)
