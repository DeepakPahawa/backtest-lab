"""IS/OOS split, walk-forward windows, and slicing without look-ahead."""

from __future__ import annotations

from itertools import pairwise

import pandas as pd

from backtestlab.core.timeframe import Timeframe
from backtestlab.experiments.spec import ExperimentSpec
from backtestlab.experiments.windows import (
    ist_midnight,
    period,
    slice_frames,
    split_windows,
    walk_forward_windows,
)
from backtestlab.sdk.testing import synthetic_h1
from backtestlab.tests.mtf_fixtures import daily_from_h1

BASE = """
experiment:
  name: w
  start: 2020-01-01
  end: 2022-12-31
  strategies: [sma_crossover]
  universes: [{name: u, symbols: [TCS]}]
"""


def _spec(extra: str = "") -> ExperimentSpec:
    return ExperimentSpec.from_yaml(BASE + extra)


def test_split_fraction_partitions_the_period() -> None:
    spec = _spec("  split: {oos_fraction: 0.25}\n")
    is_w, oos_w = split_windows(spec)
    whole = period(spec)
    assert is_w.start == whole.start
    assert is_w.end == oos_w.start
    assert oos_w.end == whole.end
    share = (oos_w.end - oos_w.start) / (whole.end - whole.start)
    assert abs(share - 0.25) < 0.01


def test_explicit_oos_start() -> None:
    spec = _spec("  split: {oos_start: 2022-01-01}\n")
    is_w, oos_w = split_windows(spec)
    assert oos_w.start == ist_midnight(pd.Timestamp("2022-01-01").date())
    assert is_w.end == oos_w.start


def test_walk_forward_rolling_and_anchored() -> None:
    spec = _spec("  walk_forward: {in_sample_months: 12, out_of_sample_months: 6}\n")
    pairs = walk_forward_windows(spec)
    assert len(pairs) == 4
    for k, (iw, ow) in enumerate(pairs):
        assert iw.end == ow.start
        assert iw.start == ist_midnight(spec.start) + pd.DateOffset(months=6 * k)
        assert ow.end <= period(spec).end
    # consecutive OOS windows tile the time after the first IS window with no overlap
    for (_, a), (_, b) in pairwise(pairs):
        assert a.end == b.start
    anchored = walk_forward_windows(
        _spec("  walk_forward: {in_sample_months: 12, out_of_sample_months: 6, anchored: true}\n")
    )
    assert {iw.start for iw, _ in anchored} == {ist_midnight(spec.start)}
    assert [iw.end for iw, _ in anchored] == [iw.end for iw, _ in pairs]


def test_walk_forward_needs_enough_history() -> None:
    spec = _spec("  walk_forward: {in_sample_months: 48, out_of_sample_months: 6}\n")
    assert walk_forward_windows(spec) == []


def test_slice_drops_bars_not_closed_by_the_cut() -> None:
    h1 = synthetic_h1(pd.Timestamp("2022-01-03").date(), pd.Timestamp("2022-03-31").date(), seed=1)
    from backtestlab.data.calendar import load_calendar
    from backtestlab.data.timeframes import add_native_bounds, load_timeframe_config

    d1 = add_native_bounds(
        daily_from_h1(h1), Timeframe.D1, load_timeframe_config(), load_calendar()
    )
    cut = ist_midnight(pd.Timestamp("2022-02-15").date())
    out = slice_frames({Timeframe.D1: d1}, cut)[Timeframe.D1]
    assert len(out) < len(d1)
    assert (pd.DatetimeIndex(out["bar_end"]) <= cut).all()
    assert out.index.max() < cut
    # nothing at or after the cut survives, and the prefix is untouched
    assert out.equals(d1.iloc[: len(out)])
