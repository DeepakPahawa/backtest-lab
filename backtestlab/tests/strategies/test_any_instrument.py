"""``any_instrument_trend`` runs unchanged on stocks, indices, ETFs and NAV-only series."""

from __future__ import annotations

import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import run_strategy
from backtestlab.sdk.testing import synthetic_frames

D1 = Timeframe.D1


def _inst(symbol: str, segment: Segment) -> Instrument:
    return Instrument(
        instrument_token=hash(symbol) % 10_000,
        tradingsymbol=symbol,
        exchange=Exchange.NSE,
        segment=segment,
    )


def _nav_only(frame: pd.DataFrame) -> pd.DataFrame:
    """A mutual-fund NAV series: one value per day, no range, no volume."""
    nav = frame.copy()
    for col in ("open", "high", "low"):
        nav[col] = nav["close"]
    nav["volume"] = 0
    return nav


CASES = [
    ("RELIANCE", Segment.EQUITY, False),
    ("NIFTY 50", Segment.INDEX, False),
    ("NIFTYBEES", Segment.EQUITY, False),  # ETFs are plain NSE equity
    ("FUND_NAV", Segment.EQUITY, True),
]


@pytest.mark.parametrize(("symbol", "segment", "nav"), CASES)
def test_runs_on_any_instrument(symbol: str, segment: Segment, nav: bool) -> None:
    frame = synthetic_frames(D1, seed=3, cycle_bars=300, cycle_amp=0.15)[D1]
    frames = {D1: _nav_only(frame) if nav else frame}
    s = registry.strategies.create("any_instrument_trend")
    plan = TimeframePlan.for_strategy(s, D1)
    assert plan.all == (D1,)
    res = run_strategy(s, _inst(symbol, segment), frames, timeframe=plan.primary)
    assert res.bars > 100
    assert res.trades
