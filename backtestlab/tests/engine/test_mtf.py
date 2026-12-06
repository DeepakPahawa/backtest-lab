"""Multi-timeframe alignment. The lookahead tests here must FAIL if a higher-timeframe bar
that has not closed yet ever becomes visible to a strategy."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backtestlab.core.interfaces import (
    IndicatorRequirement,
    NoParams,
    Strategy,
    StrategyContext,
    TimeframeNotReadyError,
)
from backtestlab.core.models import Signal
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import load_calendar
from backtestlab.data.db import MetaDB
from backtestlab.data.resampler import SeriesLoader
from backtestlab.data.store import ParquetStore
from backtestlab.data.timeframes import TimeframeConfig
from backtestlab.engine.mtf import (
    AlignmentError,
    MultiTimeframeFeed,
    TimeframePlan,
    last_closed_index,
)
from backtestlab.indicators.rsi import RSI, RsiParams
from backtestlab.tests.mtf_fixtures import RELIANCE, daily_from_h1, ist, kite_h1

H1, H4, D1, W1, MN1 = Timeframe.H1, Timeframe.H4, Timeframe.D1, Timeframe.W1, Timeframe.MN1
CAL = load_calendar()
CFG = TimeframeConfig()
START, END = date(2023, 6, 1), date(2024, 6, 28)
RSI_REQS = (
    IndicatorRequirement("rsi", {"length": 14}, timeframe=H4),
    IndicatorRequirement("rsi", {"length": 14}, timeframe=D1),
    IndicatorRequirement("rsi", {"length": 14}, timeframe=W1),
)


class Confirming(Strategy[NoParams]):
    """primary=H1, confirm=[H4, D1, W1] with an RSI on each confirm timeframe."""

    def primary_timeframe(self) -> Timeframe:
        return H1

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        return (H4, D1, W1)

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        return RSI_REQS

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        return []


def make_store(root: Path, end: date = END) -> ParquetStore:
    store = ParquetStore(root / "candles", MetaDB(root / "meta.db"))
    raw = kite_h1(START, end, CAL)
    store.write(RELIANCE, H1, raw)
    store.write(RELIANCE, D1, daily_from_h1(raw))
    return store


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> ParquetStore:
    return make_store(tmp_path_factory.mktemp("rel"))


@pytest.fixture(scope="module")
def feed(store: ParquetStore) -> MultiTimeframeFeed:
    strat = Confirming()
    plan = TimeframePlan.for_strategy(strat, default_primary=D1)
    return MultiTimeframeFeed.load(
        SeriesLoader(store, CAL, CFG), RELIANCE, plan, indicators=strat.required_indicators()
    )


def loc(frame: pd.DataFrame, stamp: pd.Timestamp) -> int:
    i = frame.index.get_loc(stamp)
    assert isinstance(i, int)
    return i


def rsi_of(frame: pd.DataFrame) -> pd.Series:
    return RSI(RsiParams(length=14)).compute(frame)


def at(feed: MultiTimeframeFeed, stamp: str) -> StrategyContext:
    i = loc(feed.primary, ist(stamp))
    return feed.context(RELIANCE, i)


# --------------------------------------------------------------------------- acceptance


def test_acceptance_load_all_reliance_timeframes(store: ParquetStore) -> None:
    loader = SeriesLoader(store, CAL, CFG)
    lengths = {tf: len(loader.load(RELIANCE, tf)) for tf in (H1, H4, D1, W1, MN1)}
    sessions = len(CAL.sessions(START, END))
    assert lengths[H1] == 7 * sessions
    assert lengths[H4] == 2 * sessions
    assert lengths[D1] == sessions
    assert 55 <= lengths[W1] <= 57
    assert lengths[MN1] == 13


def test_acceptance_a_h4_rsi_on_1115_bar_is_previous_session_close(
    feed: MultiTimeframeFeed, store: ParquetStore
) -> None:
    """On the 11:15 H1 bar the H4 RSI is from the previous session's 13:15-15:30 bar, not the
    current 09:15-13:15 bar that is still forming."""
    h4 = SeriesLoader(store, CAL, CFG).load(RELIANCE, H4)
    h4_rsi = rsi_of(h4)
    for day, prev in [
        ("2024-05-15", "2024-05-14"),
        ("2024-05-21", "2024-05-17"),
        ("2024-04-15", "2024-04-12"),
    ]:  # mid-week, after a holiday, Monday
        ctx = at(feed, f"{day} 11:15")
        seen = ctx.indicator("rsi", H4)
        prev_close_bar = ist(f"{prev} 13:15")
        forming_bar = ist(f"{day} 09:15")
        assert seen == pytest.approx(h4_rsi[prev_close_bar])
        assert seen != pytest.approx(h4_rsi[forming_bar])
        assert ctx.data(H4).timestamp == prev_close_bar.to_pydatetime()
        assert ctx.data(H4).bar_end == ist(f"{prev} 15:30")  # closed at the previous close


def test_acceptance_b_weekly_rsi_on_wednesday_is_last_weeks_close(
    feed: MultiTimeframeFeed, store: ParquetStore
) -> None:
    """A W1 RSI seen on a Wednesday H1 bar equals last week's closing RSI, not this week's."""
    w1 = SeriesLoader(store, CAL, CFG).load(RELIANCE, W1)
    w1_rsi = rsi_of(w1)
    for wed, last_week, this_week in [
        ("2024-05-15", "2024-05-06", "2024-05-13"),
        ("2024-03-27", "2024-03-18", "2024-03-26"),  # this week starts Tue (25 Mar Holi)
    ]:
        for hour in ("09:15", "12:15", "15:15"):
            ctx = at(feed, f"{wed} {hour}")
            seen = ctx.indicator("rsi", W1)
            assert seen == pytest.approx(w1_rsi[ist(last_week)])
            assert seen != pytest.approx(w1_rsi[ist(this_week)])
            assert ctx.data(W1).timestamp == ist(last_week).to_pydatetime()


def test_h4_bar_visible_exactly_when_it_closes(feed: MultiTimeframeFeed) -> None:
    # 12:15-13:15 H1 bar closes at 13:15, together with the 09:15-13:15 H4 bar.
    assert at(feed, "2024-05-15 12:15").data(H4).timestamp == ist("2024-05-15 09:15")
    assert at(feed, "2024-05-15 11:15").data(H4).timestamp == ist("2024-05-14 13:15")
    # The 15:15-15:30 H1 bar closes with the 13:15-15:30 H4 bar and the D1 bar.
    ctx = at(feed, "2024-05-15 15:15")
    assert ctx.data(H4).timestamp == ist("2024-05-15 13:15")
    assert ctx.data(D1).timestamp == ist("2024-05-15")
    assert at(feed, "2024-05-15 14:15").data(D1).timestamp == ist("2024-05-14")


def test_weekly_visible_only_after_last_session_of_week(feed: MultiTimeframeFeed) -> None:
    # (not the week of 13 May 2024: its last session is the Saturday 18 May special session)
    assert at(feed, "2024-05-10 14:15").data(W1).timestamp == ist("2024-04-29")
    assert at(feed, "2024-05-10 15:15").data(W1).timestamp == ist("2024-05-06")


# --------------------------------------------------------------------------- lookahead


def _visible(feed: MultiTimeframeFeed, i: int) -> dict[str, float]:
    ctx = feed.context(RELIANCE, i)
    out: dict[str, float] = {}
    for tf in (H4, D1, W1):
        out[f"rsi_{tf.value}"] = ctx.indicator("rsi", tf)
        if ctx.ready(tf):
            v = ctx.data(tf)
            out[f"close_{tf.value}"] = v.value("close")
            out[f"n_{tf.value}"] = float(len(v))
    return out


def test_no_lookahead_against_truncated_history(feed: MultiTimeframeFeed, tmp_path: Path) -> None:
    """Rebuild everything from history that ends at primary bar i, as if trading live. What a
    strategy sees at bar i must be identical; any leak of a later bar would change it."""
    rng = np.random.default_rng(3)
    primary = feed.primary
    picks = sorted(rng.choice(np.arange(500, len(primary)), size=12, replace=False))
    for k, i in enumerate(picks):
        stamp = primary.index[int(i)]
        store = ParquetStore(tmp_path / f"t{k}" / "candles", MetaDB(tmp_path / f"t{k}" / "m.db"))
        raw = kite_h1(START, END, CAL)
        raw = raw[raw.index <= stamp]  # bars up to and including i only
        store.write(RELIANCE, H1, raw)
        store.write(RELIANCE, D1, daily_from_h1(raw))  # today's daily bar is partial
        plan = TimeframePlan(H1, (H4, D1, W1))
        cut = MultiTimeframeFeed.load(
            SeriesLoader(store, CAL, CFG), RELIANCE, plan, indicators=RSI_REQS
        )
        assert cut.primary.index[-1] == stamp
        full_view, cut_view = _visible(feed, i), _visible(cut, len(cut) - 1)
        assert full_view.keys() == cut_view.keys(), stamp
        for key, value in full_view.items():
            assert cut_view[key] == pytest.approx(value, nan_ok=True), (stamp, key)


def test_no_lookahead_when_future_bars_change(feed: MultiTimeframeFeed) -> None:
    """Scrambling every higher bar that has not closed by bar i must not change bar i's view."""
    i = loc(feed.primary, ist("2024-05-15 11:15"))
    end_i = feed.primary["bar_end"].iloc[i]
    before = _visible(feed, i)
    frames = {H1: feed.primary[["open", "high", "low", "close", "volume", "bar_start", "bar_end"]]}
    for tf in (H4, D1, W1):
        f = feed.frames[tf][["open", "high", "low", "close", "volume", "bar_start", "bar_end"]]
        f = f.copy()
        future = f["bar_end"] > end_i
        assert future.any()
        for c in ("open", "high", "low", "close"):
            f.loc[future, c] = f.loc[future, c] * 3.0
        frames[tf] = f
    scrambled = MultiTimeframeFeed(TimeframePlan(H1, (H4, D1, W1)), frames, RSI_REQS)
    assert _visible(scrambled, i) == pytest.approx(before, nan_ok=True)


def test_naive_start_alignment_would_leak(feed: MultiTimeframeFeed) -> None:
    """Control: aligning on bar START (a common bug) exposes the forming 09:15 H4 bar at 11:15.
    The bar_end alignment used by the feed does not."""
    h4 = feed.frames[H4]
    stamp = ist("2024-05-15 11:15")
    naive = h4.index[int(h4.index.searchsorted(stamp, side="right")) - 1]
    assert naive == ist("2024-05-15 09:15")  # the leak the feed must avoid
    assert at(feed, "2024-05-15 11:15").data(H4).timestamp != naive.to_pydatetime()


def test_views_cannot_reach_future_rows(feed: MultiTimeframeFeed) -> None:
    ctx = at(feed, "2024-05-15 11:15")
    h4 = ctx.data(H4)
    assert h4.frame.index[-1] == ist("2024-05-14 13:15")
    assert (h4.frame["bar_end"] <= ctx.bar.bar_end).all()
    with pytest.raises(IndexError):
        h4.value("close", ago=-1)


def test_aligned_matches_advance(feed: MultiTimeframeFeed) -> None:
    aligned = feed.aligned(W1, "rsi")
    for stamp in ("2024-05-15 11:15", "2024-01-03 09:15", "2024-06-28 15:15"):
        i = loc(feed.primary, ist(stamp))
        assert aligned.iloc[i] == pytest.approx(
            feed.context(RELIANCE, i).indicator("rsi", W1), nan_ok=True
        )


# --------------------------------------------------------------------------- API


def test_not_ready_before_first_close(feed: MultiTimeframeFeed) -> None:
    ctx = feed.context(RELIANCE, 0)  # first H1 bar: no W1 or D1 bar has closed yet
    assert not ctx.ready(W1)
    assert np.isnan(ctx.indicator("rsi", W1))
    with pytest.raises(TimeframeNotReadyError):
        ctx.data(W1)


def test_unrequested_timeframe_is_an_error(feed: MultiTimeframeFeed) -> None:
    ctx = at(feed, "2024-05-15 11:15")
    with pytest.raises(KeyError, match="not requested"):
        ctx.data(MN1)
    with pytest.raises(KeyError):
        ctx.indicator("rsi", MN1)


def test_primary_data_and_indicator(store: ParquetStore) -> None:
    plan = TimeframePlan(H1, (H4,))
    reqs = (IndicatorRequirement("rsi", {"length": 14}, alias="rsi14"),)
    f = MultiTimeframeFeed.load(SeriesLoader(store, CAL, CFG), RELIANCE, plan, indicators=reqs)
    ctx = f.context(RELIANCE, 100)
    assert ctx.data() is ctx.bar
    assert ctx.indicator("rsi14") == pytest.approx(rsi_of(f.primary).iloc[100])
    assert ctx.indicator("rsi14", ago=1) == pytest.approx(rsi_of(f.primary).iloc[99])


def test_plan_validation() -> None:
    with pytest.raises(AlignmentError, match="higher than primary"):
        TimeframePlan(H4, (H1,))
    with pytest.raises(AlignmentError, match="duplicates"):
        TimeframePlan(H1, (D1, D1))
    assert TimeframePlan.for_strategy(Confirming(), D1) == TimeframePlan(H1, (H4, D1, W1))


def test_frames_need_bar_end(feed: MultiTimeframeFeed) -> None:
    bad = {H1: feed.primary, H4: feed.frames[H4].drop(columns="bar_end")}
    with pytest.raises(AlignmentError, match="bar_end"):
        MultiTimeframeFeed(TimeframePlan(H1, (H4,)), bad)


def test_last_closed_index() -> None:
    higher = np.array([10, 20, 30])
    assert last_closed_index(np.array([5, 10, 19, 20, 35]), higher).tolist() == [-1, 0, 0, 1, 2]


def test_merge_mode_alignment(tmp_path: Path) -> None:
    """With the 15:15 bar merged into 14:15, that bar ends 15:30 and sees the day's close."""
    store = make_store(tmp_path, end=date(2023, 9, 29))
    loader = SeriesLoader(store, CAL, TimeframeConfig(h1_last_bar="merge"))
    f = MultiTimeframeFeed.load(loader, RELIANCE, TimeframePlan(H1, (H4, D1)))
    assert f.primary.attrs["h1_last_bar"] == "merge"
    i = loc(f.primary, ist("2023-09-28 14:15"))
    ctx = f.context(RELIANCE, i)
    assert ctx.data(D1).timestamp == ist("2023-09-28")
    assert ctx.data(H4).timestamp == ist("2023-09-28 13:15")
