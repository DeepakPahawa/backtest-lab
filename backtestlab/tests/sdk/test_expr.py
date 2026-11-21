"""The rule expression language: parsing, safety, evaluation and no-lookahead alignment."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd
import pytest

from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.indicators.ema import EMA
from backtestlab.indicators.rsi import RSI
from backtestlab.sdk.expr import (
    Ago,
    Binary,
    Call,
    Evaluator,
    ExpressionError,
    OnTimeframe,
    parse,
)
from backtestlab.sdk.testing import synthetic_frames

H4, D1, W1 = Timeframe.H4, Timeframe.D1, Timeframe.W1


@pytest.fixture(scope="module")
def frames() -> FrameSet:
    fr = synthetic_frames(
        H4,
        (D1, W1),
        start=pd.Timestamp("2023-01-02").date(),
        end=pd.Timestamp("2024-06-28").date(),
        seed=5,
    )
    return FrameSet(H4, fr)


def ev(frames: FrameSet, text: str, **params: object) -> pd.Series:
    return Evaluator(frames, params, text=text).condition(parse(text), H4)


def num(frames: FrameSet, text: str, **params: object) -> pd.Series:
    out = Evaluator(frames, params, text=text).eval(parse(text), H4)
    assert isinstance(out, pd.Series)
    return out


def test_parse_shapes() -> None:
    node = parse("EMA(50, close)[D1] > EMA(200, close)[D1]")
    assert isinstance(node, Binary)
    assert node.op == ">"
    assert isinstance(node.left, OnTimeframe)
    assert node.left.timeframe is D1
    assert isinstance(node.left.operand, Call)
    assert node.left.operand.func == "EMA"
    assert isinstance(parse("close[1]"), Ago)
    assert isinstance(parse("close[4H]"), OnTimeframe)
    both = parse("a and b or not c")
    assert isinstance(both, Binary)
    assert both.op == "or"


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("close >", "Unexpected 'end of expression'"),
        ("close > > 3", "Unexpected '>'"),
        ("EMA(50)[H2]", "Unknown timeframe 'H2'"),
        ("1 < close < 2", "Chained comparisons"),
        ("close $ 3", "Unexpected character '$'"),
        ("(close > 3", "Expected ')'"),
        ("", "Empty expression"),
    ],
)
def test_syntax_errors_point_at_the_problem(text: str, fragment: str) -> None:
    with pytest.raises(ExpressionError, match=re.escape(fragment)):
        parse(text)


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("__import__('os')", "Unknown function '__import__'"),
        ("__import__('os').system('echo hi')", "Unexpected '\\('"),
        ("open.__class__ > 0", "only applies to an indicator call"),
        ("EVAL(1)", "Unknown function 'EVAL'"),
        ("foo > 1", "Unknown name 'foo'"),
        ("EMA(length=-3) > 1", "length"),
        ("EMA(1, 2, 3) > 1", "no parameter left"),
        ("RSI(14, close, bogus=1) > 1", "unknown parameter 'bogus'"),
        ("EMA(close) [1D] > close [W1] and EMA(10)[H1] > 0", "lower than"),
    ],
)
def test_unsafe_or_unknown_names_are_rejected(text: str, fragment: str) -> None:
    with pytest.raises(ExpressionError, match=fragment):
        Evaluator(None, {}, text=text).analyze(parse(text), H4)


def test_indicator_values_match_the_plugins(frames: FrameSet) -> None:
    h4 = frames[H4]
    rsi = num(frames, "RSI(14, close)")
    pd.testing.assert_series_equal(
        rsi, RSI.from_config({"length": 14}).compute(h4), check_names=False
    )
    ema = num(frames, "EMA(length=20, source=hlc3)")
    want = EMA.from_config({"length": 20, "source": "hlc3"}).compute(h4)
    pd.testing.assert_series_equal(ema, want, check_names=False)


def test_params_resolve_by_name(frames: FrameSet) -> None:
    a = num(frames, "EMA(n)", n=30)
    b = num(frames, "EMA(30)")
    pd.testing.assert_series_equal(a, b)
    assert ev(frames, "close > level", level=0).all()


def test_crossover_and_bars_ago(frames: FrameSet) -> None:
    h4 = frames[H4]
    rsi = RSI.from_config({"length": 14}).compute(h4)
    got = ev(frames, "crossover(RSI(14), 30)")
    want = ((rsi > 30) & (rsi.shift(1) <= 30)).fillna(False)
    assert got.equals(want.astype(bool))
    assert got.any()
    prev = num(frames, "close[2]")
    pd.testing.assert_series_equal(prev, h4["close"].shift(2), check_names=False)


def test_helpers(frames: FrameSet) -> None:
    c = frames[H4]["close"]
    pd.testing.assert_series_equal(
        num(frames, "highest(close, 5)"), c.rolling(5).max(), check_names=False
    )
    rising = ev(frames, "rising(close, 2)")
    want = (c > c.shift(1)) & (c.shift(1) > c.shift(2))
    assert rising.equals(want)
    assert ev(frames, "between(close, low, high)").all()
    assert not ev(frames, "close > high").any()
    pct = num(frames, "pct_change(close, 1)")
    np.testing.assert_allclose(pct.dropna(), (c.pct_change() * 100).dropna())


def test_warmup_nan_never_fires(frames: FrameSet) -> None:
    got = ev(frames, "EMA(200) < close or EMA(200) >= close")
    assert not got.iloc[:199].any()
    assert got.iloc[200:].all()


def test_higher_timeframe_uses_only_closed_bars(frames: FrameSet) -> None:
    """At each 4H bar the D1 value must be the last day whose bar_end <= the 4H bar_end."""
    d1 = frames[D1]
    h4 = frames[H4]
    got = num(frames, "close[D1]")
    d1_ends = pd.DatetimeIndex(d1["bar_end"])
    for ts, end in zip(h4.index[::7], pd.DatetimeIndex(h4["bar_end"])[::7], strict=True):
        closed = d1[d1_ends <= end]
        want = closed["close"].iloc[-1] if len(closed) else np.nan
        val = got.loc[ts]
        assert (np.isnan(want) and np.isnan(val)) or val == want, ts
        # the day still forming at this 4H bar is never the one used
        today = d1[pd.DatetimeIndex(d1.index).normalize() == ts.normalize()]
        if len(today) and pd.Timestamp(today["bar_end"].iloc[0]) > end and len(closed):
            assert closed.index[-1] < today.index[0]


def test_truncation_does_not_change_past_values(frames: FrameSet) -> None:
    """Evaluating on a history cut at time T gives the same values up to T (causal)."""
    text = "EMA(10)[D1] > EMA(20)[D1] and crossover(RSI(14), 40) or close[W1] > close"
    full = ev(frames, text)
    cut_at = frames[H4].index[len(frames[H4]) // 2]
    cut = FrameSet(H4, {tf: f[f.index <= cut_at] for tf, f in frames.frames.items()})
    part = ev(cut, text)
    assert part.equals(full.loc[part.index])


def test_condition_must_be_boolean(frames: FrameSet) -> None:
    with pytest.raises(ExpressionError, match="not true/false"):
        ev(frames, "EMA(10) + 1")


def test_attribute_of_multi_output_indicator(frames: FrameSet) -> None:
    fs = FrameSet(D1, frames.frames)
    text = "VWAP(anchor=month, bands=1).upper_1 >= VWAP(anchor=month)"
    got = Evaluator(fs, {}, text=text).condition(parse(text), D1)
    assert got.iloc[30:].all()
    t = "VWAP(anchor=month, bands=1).nope > 0"
    with pytest.raises(ExpressionError, match="no column 'nope'"):
        Evaluator(fs, {}, text=t).condition(parse(t), D1)


def test_analysis_collects_requirements() -> None:
    text = "EMA(50)[D1] > EMA(200)[D1] and crossover(RSI(14), 30) and pattern(double_bottom)[W1]"
    a = Evaluator(None, {}, text=text).analyze(parse(text), H4)
    assert a.timeframes == {D1, W1}
    assert {(r.name, r.timeframe) for r in a.indicators.values()} == {("ema", D1), ("rsi", H4)}
    assert [(r.name, r.timeframe) for r in a.patterns.values()] == [("double_bottom", W1)]
