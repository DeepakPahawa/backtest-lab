"""The vectorised / cached hot paths give exactly what the simple versions did."""

from __future__ import annotations

import gc
from datetime import date, time

import numpy as np
import pandas as pd

from backtestlab.core import bars as bars_mod
from backtestlab.core.bars import BarView, column_array
from backtestlab.core.market import IST
from backtestlab.data.calendar import TradingCalendar
from backtestlab.data.timeframes import (
    TimeframeConfig,
    _at,
    daily_bar_end,
    intraday_bar_end,
    load_timeframe_config,
    session_closes,
)
from backtestlab.tests.conftest import make_bars

SPECIAL = date(2024, 11, 1)  # Muhurat: an evening session
CAL = TradingCalendar(holidays=[date(2024, 1, 26)], special_sessions=[SPECIAL, date(2024, 3, 2)])


def _config() -> TimeframeConfig:
    cfg = load_timeframe_config()
    return cfg.model_copy(update={"special_session_hours": {SPECIAL: (time(18, 0), time(19, 0))}})


def test_session_closes_match_the_per_day_reference() -> None:
    cfg = _config()
    days = [d.date() for d in pd.date_range("2024-01-20", "2024-03-10", freq="D")] + [SPECIAL]
    idx = pd.DatetimeIndex([pd.Timestamp(d, tz=IST) for d in sorted(days)]).as_unit("ns")
    reference = pd.DatetimeIndex(
        [_at(d, cfg.session_close(d, CAL)) for d in idx.date], tz=idx.tz
    ).as_unit("ns")
    got = session_closes(idx, cfg, CAL)
    assert got.equals(reference)
    assert str(got.dtype) == str(reference.dtype)
    assert daily_bar_end(idx, cfg, CAL).equals(reference)
    assert session_closes(idx[:0], cfg, CAL).empty


def test_special_session_without_hours_closes_at_end_of_day() -> None:
    cfg = load_timeframe_config()
    idx = pd.DatetimeIndex([pd.Timestamp("2024-03-02 09:15", tz=IST)]).as_unit("ns")
    assert session_closes(idx, cfg, CAL)[0] == pd.Timestamp("2024-03-02 23:59:59", tz=IST)


def test_intraday_bar_end_is_capped_at_the_close() -> None:
    cfg = _config()
    idx = pd.DatetimeIndex(
        [pd.Timestamp("2024-02-01 14:15", tz=IST), pd.Timestamp("2024-02-01 15:15", tz=IST)]
    )
    ends = intraday_bar_end(idx, 60, cfg, CAL)
    assert list(ends) == [
        pd.Timestamp("2024-02-01 15:15", tz=IST),
        pd.Timestamp("2024-02-01 15:30", tz=IST),
    ]


def test_column_array_is_cached_per_frame_and_dropped_with_it() -> None:
    df = make_bars(5)
    a = column_array(df, "close")
    assert column_array(df, "close") is a
    assert np.array_equal(a, df["close"].to_numpy())
    assert BarView(df, 3).value("close", ago=1) == df["close"].iloc[2]
    key = id(df)
    assert key in bars_mod._COLUMN_CACHE
    del df, a
    gc.collect()
    assert key not in bars_mod._COLUMN_CACHE


def test_column_array_never_serves_another_frames_data() -> None:
    first = make_bars(4)
    column_array(first, "close")
    # a new frame that happens to reuse the old id must not see the old arrays
    second = make_bars(4).assign(close=[1.0, 2.0, 3.0, 4.0])
    bars_mod._COLUMN_CACHE[id(second)] = bars_mod._COLUMN_CACHE[id(first)]
    assert column_array(second, "close").tolist() == [1.0, 2.0, 3.0, 4.0]
