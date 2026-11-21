from __future__ import annotations

from datetime import date, time
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar, load_calendar
from backtestlab.data.db import MetaDB
from backtestlab.data.store import ParquetStore
from backtestlab.data.timeframes import (
    END_OF_DAY,
    H1AnchorError,
    TimeframeConfig,
    add_native_bounds,
    check_h1_anchoring,
    load_h1,
    load_timeframe_config,
    merge_last_h1_bar,
)
from backtestlab.settings import get_settings
from backtestlab.tests.mtf_fixtures import RELIANCE, ist, kite_h1

CAL = load_calendar()
CFG = TimeframeConfig()
MUHURAT = date(2024, 11, 1)  # listed as a special session (and a holiday) in nse_holidays.yaml


def bars_at(*stamps: str) -> pd.DataFrame:
    idx = pd.DatetimeIndex([ist(s) for s in stamps])
    n = len(idx)
    return pd.DataFrame(
        {
            "open": [10.0] * n,
            "high": [11.0] * n,
            "low": [9.0] * n,
            "close": [10.5] * n,
            "volume": [100.0] * n,
        },
        index=idx,
    )


# --------------------------------------------------------------------------- anchoring


def test_kite_grid_passes() -> None:
    check_h1_anchoring(kite_h1(date(2024, 1, 1), date(2024, 1, 31), CAL), CAL)


@pytest.mark.parametrize(
    "stamp",
    [
        "2024-01-02 09:00",
        "2024-01-02 10:00",
        "2024-01-02 09:45",
        "2024-01-02 08:15",
        "2024-01-02 15:30",
        "2024-01-02 16:15",
    ],
)
def test_off_grid_bar_fails_loudly(stamp: str) -> None:
    df = bars_at("2024-01-02 09:15", stamp).sort_index()
    with pytest.raises(H1AnchorError, match="never shifted"):
        check_h1_anchoring(df, CAL)


def test_clock_hour_aligned_day_fails() -> None:
    """If Kite ever switched to clock hours (09:00, 10:00, ...) every bar must be rejected."""
    df = bars_at(*(f"2024-01-02 {h:02d}:00" for h in range(9, 16)))
    with pytest.raises(H1AnchorError, match="7 60minute bar"):
        check_h1_anchoring(df, CAL)


def test_special_session_anchors_to_its_own_first_bar() -> None:
    check_h1_anchoring(bars_at("2024-11-01 18:00", "2024-11-01 19:00"), CAL)
    with pytest.raises(H1AnchorError):
        check_h1_anchoring(bars_at("2024-11-01 18:00", "2024-11-01 18:30"), CAL)


def test_load_h1_rejects_misaligned_store(store: ParquetStore) -> None:
    store.write(RELIANCE, Timeframe.H1, bars_at("2024-01-02 09:15", "2024-01-02 10:00"))
    with pytest.raises(H1AnchorError):
        load_h1(store, RELIANCE, CFG, CAL)
    # The stored data is left untouched (nothing was shifted).
    assert list(pd.DatetimeIndex(store.read(RELIANCE, Timeframe.H1).index).time) == [
        time(9, 15),
        time(10, 0),
    ]


# --------------------------------------------------------------------------- bar bounds


def test_h1_bar_end_and_partial_last_bar() -> None:
    h1 = add_native_bounds(kite_h1(date(2024, 1, 2), date(2024, 1, 2), CAL), Timeframe.H1, CFG, CAL)
    assert list(h1["bar_start"]) == list(h1.index)
    ends = [t.strftime("%H:%M") for t in h1["bar_end"]]
    assert ends == ["10:15", "11:15", "12:15", "13:15", "14:15", "15:15", "15:30"]


def test_daily_bar_end_is_session_close() -> None:
    d1 = add_native_bounds(bars_at("2024-01-02 00:00", "2024-11-01 00:00"), Timeframe.D1, CFG, CAL)
    assert d1["bar_end"].iloc[0] == ist("2024-01-02 15:30")
    # Special session with no configured hours: assumed open until the end of its day.
    assert d1["bar_end"].iloc[1].time() == END_OF_DAY


def test_special_session_hours_from_config() -> None:
    cfg = TimeframeConfig(special_session_hours={MUHURAT: (time(18, 0), time(19, 0))})
    h1 = add_native_bounds(bars_at("2024-11-01 18:00"), Timeframe.H1, cfg, CAL)
    assert h1["bar_end"].iloc[0] == ist("2024-11-01 19:00")
    d1 = add_native_bounds(bars_at("2024-11-01 00:00"), Timeframe.D1, cfg, CAL)
    assert d1["bar_end"].iloc[0] == ist("2024-11-01 19:00")


# --------------------------------------------------------------------------- last-bar option


def test_merge_last_bar_into_1415() -> None:
    raw = kite_h1(date(2024, 1, 2), date(2024, 1, 3), CAL)
    h1 = add_native_bounds(raw, Timeframe.H1, CFG, CAL)
    merged = merge_last_h1_bar(h1, CAL)
    assert len(merged) == 12
    bar = merged.loc[ist("2024-01-02 14:15")]
    a, b = raw.loc[ist("2024-01-02 14:15")], raw.loc[ist("2024-01-02 15:15")]
    assert bar["open"] == a["open"]
    assert bar["high"] == max(a["high"], b["high"])
    assert bar["low"] == min(a["low"], b["low"])
    assert bar["close"] == b["close"]
    assert bar["volume"] == a["volume"] + b["volume"]
    assert bar["bar_end"] == ist("2024-01-02 15:30")
    assert ist("2024-01-02 15:15") not in merged.index


def test_load_h1_records_choice(store: ParquetStore) -> None:
    store.write(RELIANCE, Timeframe.H1, kite_h1(date(2024, 1, 2), date(2024, 1, 2), CAL))
    sep = load_h1(store, RELIANCE, CFG, CAL)
    assert sep.attrs["h1_last_bar"] == "separate"
    assert len(sep) == 7
    merged = load_h1(store, RELIANCE, TimeframeConfig(h1_last_bar="merge"), CAL)
    assert merged.attrs["h1_last_bar"] == "merge"
    assert len(merged) == 6


def test_run_settings_record_choice() -> None:
    s = TimeframeConfig(h1_last_bar="merge").run_settings()
    assert s["h1_last_bar"] == "merge"
    assert s["h4_bucket_starts"] == ["09:15", "13:15"]
    assert s["timeframe_config"] != CFG.run_settings()["timeframe_config"]


# --------------------------------------------------------------------------- config


def test_bundled_config_defaults() -> None:
    cfg = load_timeframe_config()
    assert cfg.h1_last_bar == "separate"
    assert cfg.h4_bucket_starts == (time(9, 15), time(13, 15))


def test_config_file_override(tmp_path: Path) -> None:
    p = tmp_path / "timeframes.yaml"
    p.write_text(
        'h1_last_bar: merge\nh4_bucket_starts: ["09:15", "12:15"]\n'
        "special_session_hours:\n  2024-11-01: ['18:00', '19:00']\n"
    )
    cfg = load_timeframe_config(p)
    assert cfg.h1_last_bar == "merge"
    assert cfg.h4_bucket_starts == (time(9, 15), time(12, 15))
    assert cfg.special_session_hours[MUHURAT] == (time(18, 0), time(19, 0))


@pytest.mark.parametrize(
    "starts",
    [("10:15",), ("09:15", "09:45"), ("13:15", "09:15"), ()],
)
def test_bad_bucket_config_rejected(starts: tuple[str, ...]) -> None:
    with pytest.raises(ValidationError):
        TimeframeConfig.model_validate({"h4_bucket_starts": starts})


# --------------------------------------------------------------------------- real data


def _real_store() -> ParquetStore | None:
    settings = get_settings()
    if not settings.database_path.exists():
        return None
    store = ParquetStore(settings.candles_dir, MetaDB(settings.database_path))
    return store if store.files(RELIANCE, Timeframe.H1) else None


@pytest.mark.skipif(_real_store() is None, reason="no RELIANCE 60minute data in the local store")
def test_real_stored_h1_is_kite_anchored() -> None:
    """Runs on whatever RELIANCE 60minute data `backtestlab data fetch` has stored."""
    store = _real_store()
    assert store is not None
    df = store.read(RELIANCE, Timeframe.H1)
    check_h1_anchoring(df, load_calendar())
    regular = [d for d in sorted(set(pd.DatetimeIndex(df.index).date)) if not CAL.is_special(d)]
    assert regular, "no regular sessions stored"
    times = pd.Series(pd.DatetimeIndex(df.index).time)
    assert set(times) <= {time(h, 15) for h in range(9, 16)}


def test_calendar_fingerprint_changes() -> None:
    a = TradingCalendar([date(2024, 1, 26)])
    b = TradingCalendar([date(2024, 1, 26)], [date(2024, 1, 20)])
    assert a.fingerprint() != b.fingerprint()
    assert a.fingerprint() == TradingCalendar([date(2024, 1, 26)]).fingerprint()
