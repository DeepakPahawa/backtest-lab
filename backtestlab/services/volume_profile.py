"""Volume Profile page: where a stock's volume traded, per day / week / month, from stored bars.

Inputs: an NSE symbol with stored daily bars, the period (``day``, ``week`` or ``month``), how
many periods to show ending at ``end`` (default: the last stored bar), the number of price rows
and the value-area share. The profile maths (rows, spreading each bar's volume over its
high-low range, POC, value area) is ``indicators/volume_profile.py``.

Which bars build each period's profile
--------------------------------------

The finest stored bars that cover **every** trading day of the period (trading days are the
days with a stored daily bar):

1. ``5min``, if each of those days is a full session: at least 72 of the 75 bars, the first
   starting by 09:20 and the last at 15:25;
2. else ``1H``, if each day has all 7 hourly bars (09:15 ... 15:15);
3. else ``1D``. A one-day profile from a single daily bar would spread the day's volume evenly
   over its range and say nothing about where it traded, so such a day has no profile (POC,
   VAH, VAL are null and ``rows`` is empty). Week and month profiles from 1D bars are rough.

Each period reports the source it used, so the accuracy is visible. Stored 5-minute data is
patchy (whole days here and there), so different periods of one symbol can use different
sources.

Timing
------

"As of" is ``end`` at 23:59 when given (a historical view), else now; bars after it are never
loaded. A period is ``complete`` when either

* a stored daily bar after the period exists (up to "as of"): the next period has started, the
  same rule as the ``volume_profile`` indicator; or
* the data holds the period's **last scheduled session** (NSE holiday calendar), "as of" is
  past that session's close (15:30 IST), and the daily series was last written after that
  close, so the stored bar is not a mid-session copy.

Otherwise the period is in progress (its profile is "so far") or its data is cut short (stale
data, or an "as of" inside it): never final. The ``levels`` block (what to watch now) is the
**latest complete** period's POC / VAH / VAL; when that period has no profile (a day with only
a daily bar) there are no levels rather than older ones. ``last_is_close`` says whether the
latest daily bar is a finished session's close or a price from a session still open.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar
from backtestlab.data.timeutil import now_ist
from backtestlab.indicators.volume_profile import build_profile, period_keys
from backtestlab.services.common import NotFoundError, ServiceError, get_ctx

ProfilePeriod = Literal["day", "week", "month"]
Source = Literal["5min", "1H", "1D"]

# A full session: at least this many bars, the first by 09:20, the last starting at or after.
FULL_DAY: dict[str, tuple[int, time]] = {"5min": (72, time(15, 25)), "1H": (7, time(15, 15))}
FIRST_BAR_BY = time(9, 20)
SESSION_END = time(15, 30)


class VolumeProfileRequest(BaseModel):
    symbol: str = Field(min_length=1, description="NSE symbol, e.g. RELIANCE")
    period: ProfilePeriod = "month"
    count: int = Field(default=6, ge=1, le=60, description="Periods to show, newest last")
    rows: int = Field(default=40, ge=10, le=200, description="Price rows per profile")
    value_area_pct: float = Field(default=70.0, ge=50, le=95)
    end: date | None = Field(default=None, description="Last day shown; default last stored bar")


class ProfileRow(BaseModel):
    low: float
    high: float
    volume: float
    in_value_area: bool


class PeriodProfile(BaseModel):
    start: date
    end: date
    complete: bool
    source: Source
    bars: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    poc: float | None
    vah: float | None
    val: float | None
    rows: list[ProfileRow]


class DailyBar(BaseModel):
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: float


class Levels(BaseModel):
    """The last complete period's levels against the latest close."""

    period_start: date
    period_end: date
    poc: float
    vah: float
    val: float
    last_close: float
    last_date: date
    last_is_close: bool
    close_vs_poc_pct: float
    position: Literal["above value area", "inside value area", "below value area"]


class VolumeProfileResult(BaseModel):
    symbol: str
    period: ProfilePeriod
    rows: int
    value_area_pct: float
    profiles: list[PeriodProfile]
    daily: list[DailyBar]
    levels: Levels | None


class SymbolInfo(BaseModel):
    symbol: str
    first: date | None
    last: date | None
    has_5min: bool
    has_1h: bool


def list_symbols() -> list[SymbolInfo]:
    """NSE symbols with stored daily bars, and whether finer bars exist for them."""
    series = get_ctx().store.list_series()
    by_key: dict[str, dict[str, object]] = {}
    for s in series:
        if not s.key.startswith("NSE:"):
            continue
        by_key.setdefault(s.key, {})[s.timeframe.value] = s
    out = []
    for key, tfs in sorted(by_key.items()):
        d1 = tfs.get(Timeframe.D1.value)
        if d1 is None:
            continue
        out.append(
            SymbolInfo(
                symbol=key.split(":", 1)[1],
                first=d1.first_ts.date() if d1.first_ts else None,  # type: ignore[attr-defined]
                last=d1.last_ts.date() if d1.last_ts else None,  # type: ignore[attr-defined]
                has_5min=Timeframe.M5.value in tfs,
                has_1h=Timeframe.H1.value in tfs,
            )
        )
    return out


@dataclass(frozen=True, slots=True)
class Clock:
    """What "complete" is judged against: the as-of moment, the holiday calendar and when the
    daily series was last written (``None``: unknown, trusted)."""

    as_of: datetime
    calendar: TradingCalendar
    d1_updated: datetime | None = None

    def closed(self, day: date) -> bool:
        """``day``'s session has closed by "as of" and the stored bars were written after."""
        close = datetime.combine(day, SESSION_END, tzinfo=IST)
        return self.as_of >= close and (self.d1_updated is None or self.d1_updated >= close)


def _full_days(bars: pd.DataFrame | None, tf: str) -> set[date]:
    if bars is None or bars.empty:
        return set()
    min_bars, last_from = FULL_DAY[tf]
    local = pd.DatetimeIndex(bars.index).tz_convert(IST)
    g = pd.Series(local.time, index=local).groupby(local.date)
    stats = g.agg(["count", "min", "max"])
    ok = (stats["count"] >= min_bars) & (stats["min"] <= FIRST_BAR_BY) & (stats["max"] >= last_from)
    return set(stats.index[ok.to_numpy()])


def _is_complete(key: pd.Period, days: set[date], later_bar: bool, clock: Clock) -> bool:
    if later_bar:
        return True
    sessions = clock.calendar.sessions(key.start_time.date(), key.end_time.date())
    return bool(sessions) and max(days) == sessions[-1] and clock.closed(sessions[-1])


def compute_profiles(
    req: VolumeProfileRequest,
    d1: pd.DataFrame,
    m5: pd.DataFrame | None,
    h1: pd.DataFrame | None,
    clock: Clock,
) -> VolumeProfileResult:
    """Pure core of :func:`run_volume_profile` (no store access); bars end at "as of"."""
    if d1.empty:
        raise ServiceError(f"no daily bars for {req.symbol} in that range")
    keys = period_keys(d1.index, req.period)
    chosen = list(pd.unique(np.asarray(keys)))[-req.count :]
    in_range = np.isin(np.asarray(keys), chosen)
    d1 = d1[in_range]
    keys = keys[in_range]
    full = {"5min": _full_days(m5, "5min"), "1H": _full_days(h1, "1H")}
    frames: dict[str, pd.DataFrame | None] = {"5min": m5, "1H": h1}

    profiles: list[PeriodProfile] = []
    for n, key in enumerate(chosen):
        day_bars = d1[np.asarray(keys == key)]
        days: set[date] = set(pd.DatetimeIndex(day_bars.index).date)
        source: Source = "1D"
        bars = day_bars
        for tf in ("5min", "1H"):
            frame = frames[tf]
            if frame is not None and days <= full[tf]:
                source = "5min" if tf == "5min" else "1H"
                bars = frame[pd.Series(pd.DatetimeIndex(frame.index).date).isin(days).to_numpy()]
                break
        # One bar spreads evenly over every row: no information about where volume traded.
        prof = build_profile(bars, req.rows, req.value_area_pct) if len(bars) > 1 else None
        rows = []
        if prof is not None:
            rows = [
                ProfileRow(
                    low=float(prof.edges[i]),
                    high=float(prof.edges[i + 1]),
                    volume=float(prof.volume[i]),
                    in_value_area=prof.va_lo_row <= i <= prof.va_hi_row,
                )
                for i in range(len(prof.volume))
            ]
        profiles.append(
            PeriodProfile(
                start=min(days),
                end=max(days),
                complete=_is_complete(key, days, n < len(chosen) - 1, clock),
                source=source,
                bars=len(bars),
                open=float(day_bars["open"].iloc[0]),
                high=float(day_bars["high"].max()),
                low=float(day_bars["low"].min()),
                close=float(day_bars["close"].iloc[-1]),
                volume=float(day_bars["volume"].sum()),
                poc=prof.poc if prof else None,
                vah=prof.vah if prof else None,
                val=prof.val if prof else None,
                rows=rows,
            )
        )

    daily = [
        DailyBar(date=ts.date(), open=r.open, high=r.high, low=r.low, close=r.close,
                 volume=r.volume)
        for ts, r in zip(d1.index, d1.itertuples(), strict=True)
    ]  # fmt: skip
    return VolumeProfileResult(
        symbol=req.symbol,
        period=req.period,
        rows=req.rows,
        value_area_pct=req.value_area_pct,
        profiles=profiles,
        daily=daily,
        levels=_levels(profiles, daily[-1], clock.closed(daily[-1].date)),
    )


def _levels(profiles: list[PeriodProfile], last: DailyBar, last_is_close: bool) -> Levels | None:
    done = [p for p in profiles if p.complete]
    if not done or done[-1].poc is None:  # never fall back to an older period silently
        return None
    p = done[-1]
    assert p.poc is not None
    assert p.vah is not None
    assert p.val is not None
    position: Literal["above value area", "inside value area", "below value area"]
    if last.close > p.vah:
        position = "above value area"
    elif last.close < p.val:
        position = "below value area"
    else:
        position = "inside value area"
    return Levels(
        period_start=p.start,
        period_end=p.end,
        poc=p.poc,
        vah=p.vah,
        val=p.val,
        last_close=last.close,
        last_date=last.date,
        last_is_close=last_is_close,
        close_vs_poc_pct=(last.close / p.poc - 1) * 100,
        position=position,
    )


def run_volume_profile(
    req: VolumeProfileRequest, now: datetime | None = None
) -> VolumeProfileResult:
    """Load the symbol's stored bars and build one profile per period."""
    ctx = get_ctx()
    symbol = req.symbol.strip().upper()
    req = req.model_copy(update={"symbol": symbol})
    info = ctx.store.series_info(f"NSE:{symbol}", Timeframe.D1)
    if info is None:
        raise NotFoundError(f"no stored daily bars for NSE:{symbol}")
    inst = info.instrument
    end = datetime.combine(req.end, time(23, 59), tzinfo=IST) if req.end else None
    d1 = ctx.loader.load(inst, Timeframe.D1, None, end)
    if d1.empty:
        raise ServiceError(f"no daily bars for {symbol} up to {req.end}")
    keys = period_keys(d1.index, req.period)
    first_key = list(pd.unique(np.asarray(keys)))[-req.count :][0]
    start = datetime.combine(first_key.start_time.date(), time(0, 0), tzinfo=IST)

    m5 = h1 = None
    if ctx.store.series_info(inst.key, Timeframe.M5) is not None:
        m5 = ctx.store.read(inst, Timeframe.M5, start, end)
    if ctx.store.series_info(inst.key, Timeframe.H1) is not None:
        h1 = ctx.loader.load(inst, Timeframe.H1, start, end)
    now = now or now_ist()
    as_of = min(now, end) if end else now
    clock = Clock(as_of=as_of, calendar=ctx.calendar, d1_updated=info.updated_at)
    return compute_profiles(req, d1, m5, h1, clock)
