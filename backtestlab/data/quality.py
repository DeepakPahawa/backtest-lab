"""Data-quality checks for stored candle series, written to the ``data_quality`` table.

Checks (severity in brackets):

* ``duplicate_bars`` [error] - repeated timestamps;
* ``non_positive_price`` [error] - zero, negative or missing OHLC;
* ``high_below_low`` [error] - high < low;
* ``ohlc_inconsistent`` [error] - open/close outside the high-low range;
* ``missing_sessions`` [warning] - NSE trading days with no bars between the first and last bar;
* ``unexpected_sessions`` [warning] - bars on weekends/holidays that are not special sessions;
* ``intraday_gaps`` [warning] - missing bar slots inside regular sessions;
* ``outside_session`` [warning] - intraday bars opening before 09:15 or at/after 15:30;
* ``price_jump`` [warning] - equity/index close-to-close moves over ``jump_threshold``, which
  usually mean an unadjusted split/bonus.
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

import numpy as np
import pandas as pd

from backtestlab.core.enums import Segment
from backtestlab.core.market import SESSION_CLOSE, SESSION_OPEN
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar
from backtestlab.data.db import MetaDB
from backtestlab.data.timeutil import now_ist

Severity = Literal["error", "warning"]
SAMPLE_SIZE = 5
SESSION_MINUTES = (
    datetime.combine(date.min, SESSION_CLOSE) - datetime.combine(date.min, SESSION_OPEN)
).seconds // 60


@dataclass(frozen=True)
class QualityIssue:
    key: str
    timeframe: Timeframe
    check: str
    severity: Severity
    count: int
    sample: tuple[str, ...] = ()


def _fmt(values: Iterable[object]) -> tuple[str, ...]:
    out = []
    for v in list(values)[:SAMPLE_SIZE]:
        out.append(v.isoformat() if hasattr(v, "isoformat") else str(v))
    return tuple(out)


def check_series(
    df: pd.DataFrame,
    instrument: Instrument,
    timeframe: Timeframe,
    calendar: TradingCalendar,
    *,
    jump_threshold: float = 0.3,
) -> list[QualityIssue]:
    key = instrument.key
    issues: list[QualityIssue] = []

    def add(check: str, severity: Severity, mask_or_items: object) -> None:
        if isinstance(mask_or_items, (pd.Series, np.ndarray)):
            mask = np.asarray(mask_or_items, dtype=bool)
            items = df.index[mask]
        else:
            items = list(mask_or_items)  # type: ignore[call-overload]
        if len(items) > 0:  # an Index has no truth value
            issues.append(QualityIssue(key, timeframe, check, severity, len(items), _fmt(items)))

    if df.empty:
        return issues
    add("duplicate_bars", "error", df.index.duplicated(keep="first"))
    ohlc = df[["open", "high", "low", "close"]]
    add("non_positive_price", "error", (ohlc.isna() | (ohlc <= 0)).any(axis=1))
    add("high_below_low", "error", df["high"] < df["low"])
    body_hi = np.maximum(df["open"], df["close"])
    body_lo = np.minimum(df["open"], df["close"])
    add("ohlc_inconsistent", "error", (df["high"] < body_hi) | (df["low"] > body_lo))

    idx = pd.DatetimeIndex(df.index)
    bar_days: list[date] = list(idx.date)
    present = set(bar_days)
    first, last = min(present), max(present)
    expected = [d for d in calendar.sessions(first, last) if calendar.covers(d)]
    add("missing_sessions", "warning", [d for d in expected if d not in present])
    add(
        "unexpected_sessions",
        "warning",
        [d for d in sorted(present) if calendar.covers(d) and not calendar.is_trading_day(d)],
    )

    if timeframe.is_intraday:
        slots = math.ceil(SESSION_MINUTES / timeframe.minutes)
        counts: dict[date, int] = {}
        for d in bar_days:
            counts[d] = counts.get(d, 0) + 1
        short = [
            d
            for d, n in sorted(counts.items())
            if n < slots
            and d not in calendar.special_sessions
            and calendar.is_trading_day(d)
            and d not in (first, last)  # first/last day may be partial (listing, live session)
        ]
        missing_slots = sum(slots - counts[d] for d in short)
        if missing_slots:
            issues.append(
                QualityIssue(key, timeframe, "intraday_gaps", "warning", missing_slots, _fmt(short))
            )
        times = np.array(idx.time)
        outside = (times < SESSION_OPEN) | (times >= SESSION_CLOSE)
        add("outside_session", "warning", outside)

    if instrument.segment in (Segment.EQUITY, Segment.INDEX) and len(df) > 1:
        ret = df["close"].pct_change().abs()
        add("price_jump", "warning", (ret > jump_threshold).to_numpy())
    return issues


def save_report(db: MetaDB, issues: Iterable[QualityIssue], run_id: str | None = None) -> str:
    run_id = run_id or uuid.uuid4().hex[:12]
    checked_at = now_ist().isoformat()
    with db.tx() as c:
        c.executemany(
            "INSERT INTO data_quality (run_id, checked_at, key, timeframe, check_name, severity,"
            " count, sample) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    run_id,
                    checked_at,
                    i.key,
                    i.timeframe.value,
                    i.check,
                    i.severity,
                    i.count,
                    json.dumps(i.sample),
                )
                for i in issues
            ],
        )
    return run_id
