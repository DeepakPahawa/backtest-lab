"""SMC trade explanation: as-of semantics and the five checks, on the hand-worked SMC fixture."""

from __future__ import annotations

import pandas as pd
import pytest

from backtestlab.indicators.smc import SmcParams
from backtestlab.services.smc import explain_trade
from backtestlab.tests.indicators.test_smc import frame

P = SmcParams(swing=1)


def test_long_entered_after_first_ob_retest() -> None:
    bars = frame()
    ex = explain_trade(bars, bars.index[8], "long", P)  # filled at bar 8's open -> bar 7 signal
    assert ex.signal_bar == bars.index[7]
    got = {c.name: c.passed for c in ex.checks}
    assert got == {
        "Market structure": True,  # BOS up at bar 5
        "Liquidity sweep": False,  # the sweep prints later, at bar 9
        "Order block": True,  # bar 7 is the first retest of OB [8, 11]
        "Fair value gap": False,  # the bar-5 gap was filled by bar 7's low
        "Premium / discount": False,  # close 11 is exactly 50% of [8, 14]
    }
    assert (ex.score, ex.verdict) == (2, "partial SMC setup")
    assert "BOS up through 13.00" in ex.checks[0].detail
    assert "8.00-11.00" in ex.checks[2].detail


def test_explanation_never_sees_later_bars() -> None:
    bars = frame()
    early = explain_trade(bars, bars.index[8], "long", P)
    cut = explain_trade(bars.iloc[:8], bars.index[8], "long", P)
    assert early.checks == cut.checks


def test_short_after_choch_is_judged_against_a_bearish_view() -> None:
    bars = frame()
    ex = explain_trade(bars, bars.index[11], "short", P)  # signal bar 10: still an up-trend
    assert not ex.checks[0].passed
    assert "against a bearish trade" in ex.checks[0].detail


def test_too_early_entry_is_an_error() -> None:
    bars = frame()
    with pytest.raises(ValueError, match="No bars before"):
        explain_trade(bars, bars.index[0], "long", P)
    with pytest.raises(ValueError, match="warm-up"):
        explain_trade(bars, bars.index[1], "long", P)


def test_mid_bar_entry_does_not_use_the_bar_in_progress() -> None:
    bars = frame()
    exact = explain_trade(bars, bars.index[8], "long", P)
    mid = explain_trade(bars, bars.index[8] + pd.Timedelta(hours=10), "long", P)  # inside bar 8
    assert mid.signal_bar == exact.signal_bar == bars.index[7]
    changed = bars.copy()
    changed.loc[bars.index[8], "close"] = 99.0  # bar 8 is still open at that time
    assert explain_trade(changed, bars.index[8] + pd.Timedelta(hours=10), "long", P) == mid


def test_bar_end_column_decides_when_a_bar_has_closed() -> None:
    bars = frame()
    bars["bar_end"] = bars.index + pd.Timedelta(hours=15)  # a session-length bar
    when = bars.index[8] + pd.Timedelta(hours=9)
    assert explain_trade(bars, when, "long", P).signal_bar == bars.index[7]
    after = bars.index[8] + pd.Timedelta(hours=16)
    assert explain_trade(bars, after, "long", P).signal_bar == bars.index[8]
