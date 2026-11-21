from __future__ import annotations

from collections.abc import Sequence
from datetime import date, time
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar, load_calendar
from backtestlab.data.resampler import (
    ResampleCache,
    SeriesLoader,
    cross_check_daily,
    cross_check_h4,
    resample_calendar_period,
    resample_h4,
)
from backtestlab.data.store import CorporateAction, ParquetStore
from backtestlab.data.timeframes import END_OF_DAY, TimeframeConfig, add_native_bounds
from backtestlab.tests.mtf_fixtures import RELIANCE, daily_from_h1, ist, kite_h1

CAL = load_calendar()
CFG = TimeframeConfig()


def frame(rows: Sequence[tuple[Any, ...]]) -> pd.DataFrame:
    idx = pd.DatetimeIndex([ist(r[0]) for r in rows]).as_unit("ns")
    return pd.DataFrame(
        [r[1:] for r in rows], index=idx, columns=["open", "high", "low", "close", "volume"]
    )


def h1(
    rows: Sequence[tuple[Any, ...]],
    cfg: TimeframeConfig = CFG,
    cal: TradingCalendar = CAL,
) -> pd.DataFrame:
    return add_native_bounds(frame(rows), Timeframe.H1, cfg, cal)


def d1(
    rows: Sequence[tuple[Any, ...]],
    cfg: TimeframeConfig = CFG,
    cal: TradingCalendar = CAL,
) -> pd.DataFrame:
    return add_native_bounds(frame(rows), Timeframe.D1, cfg, cal)


DAY = [  # one regular session, Tue 2024-01-02, hand-made values
    ("2024-01-02 09:15", 100, 105, 99, 104, 10),
    ("2024-01-02 10:15", 104, 108, 103, 107, 20),
    ("2024-01-02 11:15", 107, 107, 101, 102, 30),
    ("2024-01-02 12:15", 102, 103, 98, 99, 40),
    ("2024-01-02 13:15", 99, 100, 95, 96, 50),
    ("2024-01-02 14:15", 96, 101, 96, 100, 60),
    ("2024-01-02 15:15", 100, 102, 99, 101, 70),  # 15-minute partial bar
]


# --------------------------------------------------------------------------- 4H


def test_h4_session_anchored_hand_computed() -> None:
    out = resample_h4(h1(DAY), CFG, CAL)
    assert list(out.index) == [ist("2024-01-02 09:15"), ist("2024-01-02 13:15")]
    am, pm = out.iloc[0], out.iloc[1]
    assert (am["open"], am["high"], am["low"], am["close"], am["volume"]) == (
        100,
        108,
        98,
        99,
        100,
    )
    assert (pm["open"], pm["high"], pm["low"], pm["close"], pm["volume"]) == (
        99,
        102,
        95,
        101,
        180,
    )
    assert am["bar_end"] == ist("2024-01-02 13:15")
    assert pm["bar_end"] == ist("2024-01-02 15:30")
    assert list(out["bar_start"]) == list(out.index)


def test_h4_is_not_clock_aligned() -> None:
    out = resample_h4(h1(DAY), CFG, CAL)
    assert all(t.minute == 15 for t in out.index)
    assert ist("2024-01-02 12:00") not in out.index


def test_h4_same_from_merged_h1() -> None:
    from backtestlab.data.timeframes import merge_last_h1_bar

    sep = resample_h4(h1(DAY), CFG, CAL)
    merged = resample_h4(merge_last_h1_bar(h1(DAY), CAL), CFG, CAL)
    pd.testing.assert_frame_equal(sep, merged)


def test_h4_bucket_boundaries_from_config() -> None:
    cfg = TimeframeConfig(h4_bucket_starts=(time(9, 15), time(12, 15)))
    out = resample_h4(h1(DAY, cfg), cfg, CAL)
    assert list(out.index) == [ist("2024-01-02 09:15"), ist("2024-01-02 12:15")]
    assert out["volume"].tolist() == [60, 220]
    assert out["bar_end"].iloc[0] == ist("2024-01-02 12:15")


def test_h4_missing_hour_keeps_bucket_bounds() -> None:
    rows = [r for r in DAY if not r[0].endswith("09:15")]
    out = resample_h4(h1(rows), CFG, CAL)
    assert out.index[0] == ist("2024-01-02 09:15")  # labelled by the bucket, not first bar
    assert out["open"].iloc[0] == 104


def test_h4_oi_last() -> None:
    bars = h1(DAY)
    bars["oi"] = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]
    assert resample_h4(bars, CFG, CAL)["oi"].tolist() == [4.0, 7.0]


def test_h4_muhurat_session_non_standard_hours() -> None:
    """Muhurat 2024-11-01, 18:00-19:15 (hypothetical hours): one 4H bar from its first bar."""
    rows = [
        ("2024-11-01 18:00", 50, 52, 49, 51, 5),
        ("2024-11-01 19:00", 51, 53, 50, 52, 6),
    ]
    out = resample_h4(h1(rows), CFG, CAL)
    assert list(out.index) == [ist("2024-11-01 18:00")]
    assert out[["open", "high", "low", "close", "volume"]].iloc[0].tolist() == [50, 53, 49, 52, 11]
    # Hours not configured: the bar ends with its last 1H bar.
    assert out["bar_end"].iloc[0] == ist("2024-11-01 20:00")
    cfg = TimeframeConfig(special_session_hours={date(2024, 11, 1): (time(18, 0), time(19, 15))})
    out = resample_h4(h1(rows, cfg), cfg, CAL)
    assert out["bar_end"].iloc[0] == ist("2024-11-01 19:15")


def test_h4_special_session_at_regular_hours_uses_standard_buckets() -> None:
    rows = [(r[0].replace("2024-01-02", "2024-01-20"), *r[1:]) for r in DAY]  # Saturday session
    out = resample_h4(h1(rows), CFG, CAL)
    assert list(out.index) == [ist("2024-01-20 09:15"), ist("2024-01-20 13:15")]


# --------------------------------------------------------------------------- 1W / 1M

WEEKS = [
    # Week of 2024-01-15: Mon-Fri plus the Saturday 2024-01-20 special session.
    ("2024-01-15 00:00", 10, 12, 9, 11, 1),
    ("2024-01-16 00:00", 11, 13, 10, 12, 1),
    ("2024-01-17 00:00", 12, 15, 11, 14, 1),
    ("2024-01-18 00:00", 14, 14, 8, 9, 1),
    ("2024-01-19 00:00", 9, 10, 8, 10, 1),
    ("2024-01-20 00:00", 10, 11, 9, 10.5, 1),
    # Week of 2024-01-22: Mon 22 and Fri 26 are holidays -> Tue..Thu.
    ("2024-01-23 00:00", 10, 11, 10, 11, 2),
    ("2024-01-24 00:00", 11, 16, 11, 15, 2),
    ("2024-01-25 00:00", 15, 15, 13, 13, 2),
    # Week of 2024-01-29 (spans the month end).
    ("2024-01-29 00:00", 13, 14, 12, 13, 3),
    ("2024-01-30 00:00", 13, 13, 12, 12, 3),
    ("2024-01-31 00:00", 12, 13, 12, 13, 3),
    ("2024-02-01 00:00", 13, 17, 13, 16, 3),
    ("2024-02-02 00:00", 16, 16, 14, 15, 3),
]


def test_weekly_holiday_aware_hand_computed() -> None:
    out = resample_calendar_period(d1(WEEKS), Timeframe.W1, CFG, CAL)
    assert list(out.index) == [ist("2024-01-15"), ist("2024-01-23"), ist("2024-01-29")]
    vals = out[["open", "high", "low", "close", "volume"]].to_numpy().tolist()
    assert vals == [[10, 15, 8, 10.5, 6], [10, 16, 10, 13, 6], [13, 17, 12, 15, 15]]
    # Week 1 ends with the Saturday special session (hours unknown -> end of that day);
    # week 2's last trading day is Thursday because Friday 26 Jan is a holiday.
    assert out["bar_end"].iloc[0] == pd.Timestamp.combine(
        date(2024, 1, 20), END_OF_DAY
    ).tz_localize("Asia/Kolkata")
    assert out["bar_end"].iloc[1] == ist("2024-01-25 15:30")
    assert out["bar_end"].iloc[2] == ist("2024-02-02 15:30")


def test_weekly_sunday_muhurat_joins_its_week() -> None:
    rows = [
        ("2023-11-10 00:00", 10, 11, 9, 10, 1),  # Friday
        ("2023-11-12 00:00", 10, 12, 10, 12, 1),  # Sunday Muhurat
        ("2023-11-13 00:00", 12, 12, 11, 11, 1),  # next Monday
    ]
    out = resample_calendar_period(d1(rows), Timeframe.W1, CFG, CAL)
    assert list(out.index) == [ist("2023-11-10"), ist("2023-11-13")]
    assert out["close"].iloc[0] == 12
    assert out["bar_end"].iloc[0].date() == date(2023, 11, 12)


def test_forming_week_ends_on_scheduled_last_day() -> None:
    """Data stops on Wednesday: the week's bar_end is still Friday, so it is not 'closed'."""
    rows = [(f"2024-02-{d:02d} 00:00", 10, 11, 9, 10, 1) for d in (5, 6, 7)]
    out = resample_calendar_period(d1(rows), Timeframe.W1, CFG, CAL)
    assert out["bar_end"].iloc[0] == ist("2024-02-09 15:30")


def test_monthly_hand_computed() -> None:
    out = resample_calendar_period(d1(WEEKS), Timeframe.MN1, CFG, CAL)
    assert list(out.index) == [ist("2024-01-15"), ist("2024-02-01")]
    jan, feb = out.iloc[0], out.iloc[1]
    assert (jan["open"], jan["high"], jan["low"], jan["close"], jan["volume"]) == (
        10,
        16,
        8,
        13,
        21,
    )
    assert (feb["open"], feb["high"], feb["low"], feb["close"], feb["volume"]) == (
        13,
        17,
        13,
        15,
        6,
    )
    assert jan["bar_end"] == ist("2024-01-31 15:30")
    assert feb["bar_end"] == ist("2024-02-29 15:30")  # leap year, Thu 29th is a trading day


def test_month_ending_on_holiday() -> None:
    rows = [("2024-03-27 00:00", 10, 11, 9, 10, 1), ("2024-03-28 00:00", 10, 11, 9, 10, 1)]
    out = resample_calendar_period(d1(rows), Timeframe.MN1, CFG, CAL)
    assert out["bar_end"].iloc[0] == ist("2024-03-28 15:30")  # 29 Mar Good Friday, 30/31 weekend


def test_uncovered_year_falls_back_to_data() -> None:
    cal = TradingCalendar([date(2024, 1, 26)])  # only 2024 covered
    rows = [("2030-01-07 00:00", 10, 11, 9, 10, 1), ("2030-01-08 00:00", 10, 11, 9, 10, 1)]
    out = resample_calendar_period(d1(rows, cal=cal), Timeframe.W1, CFG, cal)
    assert out["bar_end"].iloc[0] == ist("2030-01-08 15:30")


# --------------------------------------------------------------------------- cross-checks


def test_cross_check_h4_clean_and_mismatch() -> None:
    bars = h1(DAY)
    h4 = resample_h4(bars, CFG, CAL)
    assert cross_check_h4(RELIANCE, bars, h4, CFG, CAL) == []
    bad = h4.copy()
    bad.loc[bad.index[1], "high"] = 999.0
    issues = cross_check_h4(RELIANCE, bars, bad, CFG, CAL)
    assert [i.check for i in issues] == ["h4_vs_h1_mismatch"]
    assert issues[0].severity == "error"


def test_cross_check_daily() -> None:
    bars = h1(DAY)
    daily = d1([("2024-01-02 00:00", 100, 108, 95, 101, 280)])
    assert cross_check_daily(RELIANCE, bars, daily, CAL) == []
    small_vol = d1([("2024-01-02 00:00", 100, 108, 95, 101, 282)])  # <2% off: tolerated
    assert cross_check_daily(RELIANCE, bars, small_vol, CAL) == []
    bad = d1([("2024-01-02 00:00", 100, 110, 95, 101, 400)])
    checks = {i.check for i in cross_check_daily(RELIANCE, bars, bad, CAL)}
    assert checks == {"d1_vs_h1_ohlc", "d1_vs_h1_volume"}


def test_cross_check_daily_skips_partial_days() -> None:
    bars = h1(DAY[:3])
    daily = d1([("2024-01-02 00:00", 100, 108, 95, 101, 280)])
    assert cross_check_daily(RELIANCE, bars, daily, CAL) == []


# --------------------------------------------------------------------------- loader + cache


@pytest.fixture
def reliance(store: ParquetStore) -> ParquetStore:
    raw = kite_h1(date(2024, 1, 1), date(2024, 3, 31), CAL)
    store.write(RELIANCE, Timeframe.H1, raw)
    store.write(RELIANCE, Timeframe.D1, daily_from_h1(raw))
    return store


def test_loader_serves_all_backtest_timeframes(reliance: ParquetStore) -> None:
    loader = SeriesLoader(reliance, CAL, CFG)
    for tf in (Timeframe.H1, Timeframe.H4, Timeframe.D1, Timeframe.W1, Timeframe.MN1):
        df = loader.load(RELIANCE, tf)
        assert not df.empty, tf
        assert {"bar_start", "bar_end"} <= set(df.columns)
        assert (df["bar_end"] > df["bar_start"]).all()
        assert df.attrs["h1_last_bar"] == "separate"
    sessions = len(CAL.sessions(date(2024, 1, 1), date(2024, 3, 31)))
    assert len(loader.load(RELIANCE, Timeframe.H4)) == 2 * sessions
    assert len(loader.load(RELIANCE, Timeframe.MN1)) == 3


def test_daily_matches_h1_aggregate(reliance: ParquetStore) -> None:
    loader = SeriesLoader(reliance, CAL, CFG)
    issues = cross_check_daily(
        RELIANCE, loader.load(RELIANCE, Timeframe.H1), loader.load(RELIANCE, Timeframe.D1), CAL
    )
    assert issues == []


def test_cache_hit_then_invalidated_by_base_write(reliance: ParquetStore) -> None:
    loader = SeriesLoader(reliance, CAL, CFG)
    first = loader.load(RELIANCE, Timeframe.H4)
    assert loader.built == [(RELIANCE.key, Timeframe.H4)]
    assert ResampleCache(reliance).path(RELIANCE, Timeframe.H4).exists()

    again = SeriesLoader(reliance, CAL, CFG)
    cached = again.load(RELIANCE, Timeframe.H4)
    assert again.built == []  # served from cache
    pd.testing.assert_frame_equal(first, cached, check_freq=False)

    # Revise one base bar: the cache must rebuild and reflect it.
    bar = reliance.read(RELIANCE, Timeframe.H1).loc[[ist("2024-01-02 10:15")]].copy()
    bar["high"] = 99_999.0
    reliance.write(RELIANCE, Timeframe.H1, bar)
    third = SeriesLoader(reliance, CAL, CFG)
    rebuilt = third.load(RELIANCE, Timeframe.H4)
    assert third.built == [(RELIANCE.key, Timeframe.H4)]
    assert rebuilt.loc[ist("2024-01-02 09:15"), "high"] == 99_999.0


def test_cache_invalidated_by_config_and_adjustment(reliance: ParquetStore) -> None:
    SeriesLoader(reliance, CAL, CFG).load(RELIANCE, Timeframe.W1)
    other = TimeframeConfig(h4_bucket_starts=(time(9, 15), time(12, 15)))
    loader = SeriesLoader(reliance, CAL, other)
    loader.load(RELIANCE, Timeframe.W1)
    assert loader.built == [(RELIANCE.key, Timeframe.W1)]

    before = SeriesLoader(reliance, CAL, other).load(RELIANCE, Timeframe.W1)
    split = CorporateAction("NSE", "RELIANCE", date(2024, 2, 1), "split", "1:2")
    reliance.apply_corporate_actions(RELIANCE, Timeframe.D1, [split])
    after_loader = SeriesLoader(reliance, CAL, other)
    after = after_loader.load(RELIANCE, Timeframe.W1)
    assert after_loader.built == [(RELIANCE.key, Timeframe.W1)]
    assert after["close"].iloc[0] == pytest.approx(before["close"].iloc[0] / 2)


def test_loader_slices_by_bar_start(reliance: ParquetStore) -> None:
    loader = SeriesLoader(reliance, CAL, CFG)
    df = loader.load(RELIANCE, Timeframe.H4, ist("2024-02-01"), ist("2024-02-29 23:59"))
    assert df.index[0] == ist("2024-02-01 09:15")
    assert df.index[-1] == ist("2024-02-29 13:15")


def test_loader_resample_matches_direct(reliance: ParquetStore) -> None:
    loader = SeriesLoader(reliance, CAL, CFG, use_cache=False)
    h1_bars = loader.load(RELIANCE, Timeframe.H1)
    h4 = loader.load(RELIANCE, Timeframe.H4)
    assert cross_check_h4(RELIANCE, h1_bars, h4, CFG, CAL) == []
    assert np.isclose(h4["volume"].sum(), h1_bars["volume"].sum())


def test_loader_for_run_choice(reliance: ParquetStore) -> None:
    loader = SeriesLoader(reliance, CAL, CFG).with_h1_last_bar("merge")
    df = loader.load(RELIANCE, Timeframe.H1)
    assert df.attrs["h1_last_bar"] == "merge"
    assert (pd.DatetimeIndex(df.index).time != time(15, 15)).all()
    # 4H does not depend on the choice.
    pd.testing.assert_frame_equal(
        loader.load(RELIANCE, Timeframe.H4),
        SeriesLoader(reliance, CAL, CFG).load(RELIANCE, Timeframe.H4),
        check_freq=False,
    )


def test_data_check_cross_checks(reliance: ParquetStore) -> None:
    """A misaligned 60minute bar shows up as an h1_anchoring error, not a crash."""
    from backtestlab.cli.data_cmds import Ctx, _cross_checks
    from backtestlab.settings import Settings

    ctx = Ctx(Settings())
    ctx.__dict__.update(
        store=reliance,
        db=reliance.meta,
        calendar=CAL,
        tf_config=CFG,
        loader=SeriesLoader(reliance, CAL, CFG),
    )
    assert [i for i in _cross_checks(ctx, RELIANCE, None) if i.severity == "error"] == []
    bad = reliance.read(RELIANCE, Timeframe.H1).iloc[[0]].copy()
    bad.index = bad.index + pd.Timedelta(minutes=45)
    reliance.write(RELIANCE, Timeframe.H1, bad)
    issues = _cross_checks(ctx, RELIANCE, None)
    assert [i.check for i in issues] == ["h1_anchoring"]
