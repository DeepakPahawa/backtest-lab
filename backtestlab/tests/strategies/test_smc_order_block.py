"""SMC order-block strategy: trades on cyclical data, honours its switches, never looks ahead."""

from __future__ import annotations

import pandas as pd
import pytest

from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.testing import frames_from_h1, synthetic_h1
from backtestlab.tests.strategies.test_samples import run

H1, D1 = Timeframe.H1, Timeframe.D1
NAME = "smc_order_block"


@pytest.fixture(scope="module")
def frames() -> dict[Timeframe, pd.DataFrame]:
    return frames_from_h1(synthetic_h1(seed=3, cycle_bars=300, cycle_amp=0.15), [H1, D1])


def test_trades_long_only_by_default(frames: dict[Timeframe, pd.DataFrame]) -> None:
    res = run(NAME, frames, {"require_fvg": False, "discount_only": False})
    assert res.trades
    assert {t.side.value for t in res.trades} == {"LONG"}


def test_short_side_and_filters_narrow_the_signals(frames: dict[Timeframe, pd.DataFrame]) -> None:
    loose = {"require_fvg": False, "discount_only": False, "allow_short": True}
    both = run(NAME, frames, loose)
    assert {t.side.value for t in both.trades} == {"LONG", "SHORT"}
    strict = run(NAME, frames, {**loose, "require_sweep": True, "discount_only": True})
    assert len(strict.signals) < len(both.signals)


def test_never_looks_ahead(frames: dict[Timeframe, pd.DataFrame]) -> None:
    params = {"require_fvg": False, "discount_only": False, "allow_short": True}
    full = run(NAME, frames, params)
    ends = pd.DatetimeIndex(frames[D1]["bar_end"])
    cut = ends[int(len(ends) * 0.6)]
    part = run(NAME, frames, params, cut=cut)
    before = [s for s in full.signals if pd.Timestamp(s.timestamp) < cut - pd.Timedelta(days=1)]
    assert before
    assert before == part.signals[: len(before)]
