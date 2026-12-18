"""Declarative YAML rule strategies: parsing, params, exits, patterns and discovery."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import yaml
from pydantic import ValidationError

from backtestlab.core import registry
from backtestlab.core.enums import ExitReason, Side
from backtestlab.core.exits import AtrStop, RiskRewardTarget, TimeExit
from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import run_strategy
from backtestlab.indicators.ema import EMA
from backtestlab.indicators.rsi import RSI
from backtestlab.indicators.signals import crossover
from backtestlab.sdk.expr import ExpressionError
from backtestlab.sdk.rules import RuleStrategy, build_rule_strategy, read_rule_file
from backtestlab.sdk.testing import SYNTH, frames_from_h1, synthetic_h1
from backtestlab.tests.sdk.helpers import daily

H4, D1, W1 = Timeframe.H4, Timeframe.D1, Timeframe.W1

# the example from the phase 7 brief, verbatim
BRIEF = """
name: rsi_ema_pullback_brief
timeframe: H4
confirm_timeframes: [D1]
entry_long:
  all:
    - "EMA(50, close)[D1] > EMA(200, close)[D1]"
    - "crossover(RSI(14, close), 30)"
exit:
  stop_loss: { atr: 2.0 }
  target:   { rr: 2.0 }
  time_exit_bars: 20
"""


@pytest.fixture(scope="module")
def frames() -> dict[Timeframe, pd.DataFrame]:
    h1 = synthetic_h1(seed=21, cycle_bars=260, cycle_amp=0.12)
    return frames_from_h1(h1, [H4, D1, W1])


def build(text: str) -> type[RuleStrategy]:
    return build_rule_strategy(yaml.safe_load(text))


def test_brief_example_builds_and_matches_a_hand_computation(
    frames: dict[Timeframe, pd.DataFrame],
) -> None:
    cls = build(BRIEF)
    s = cls()
    assert s.primary_timeframe() is H4
    assert s.required_timeframes() == (D1,)
    exits = s.exits()
    assert [type(r) for r in exits] == [AtrStop, RiskRewardTarget, TimeExit]
    res = run_strategy(s, SYNTH, {H4: frames[H4], D1: frames[D1]})
    assert res.trades, "expected the rules to trade on the synthetic cycles"

    fs = FrameSet(H4, frames)
    d1 = frames[D1]
    trend = fs.align(EMA.from_config({"length": 50}).compute(d1), D1) > fs.align(
        EMA.from_config({"length": 200}).compute(d1), D1
    )
    want = trend & crossover(RSI.from_config({"length": 14}).compute(frames[H4]), 30)
    got = [sig.timestamp for sig in res.signals]
    assert set(got) <= set(frames[H4].index[want])
    assert len(got) >= 1


def test_params_are_typed_validated_and_optimisable() -> None:
    cls = build("""
name: p_demo
params:
  fast: {default: 10, min: 2, max: 50, step: 4, description: fast}
  ratio: {default: 1.5, min: 1, max: 3, step: 0.5}
  kind: {default: ema, choices: [ema, sma]}
  plain: 7
entry_long: "close > EMA(fast)"
""")
    p = cls.params_model()
    assert p.model_dump() == {"fast": 10, "ratio": 1.5, "kind": "ema", "plain": 7}
    space = cls.params_model.search_space()
    assert space["fast"].values() == [2, 6, 10, 14, 18, 22, 26, 30, 34, 38, 42, 46, 50]
    assert space["ratio"].values() == [1.0, 1.5, 2.0, 2.5, 3.0]
    assert space["kind"].values() == ["ema", "sma"]
    assert "plain" not in space
    assert cls.from_config({"fast": 20}).params.fast == 20  # type: ignore[attr-defined]
    with pytest.raises(ValidationError):
        cls.from_config({"fast": 1})
    with pytest.raises(ValidationError):
        cls.from_config({"nope": 1})


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("name: x\ntimeframe: H2\nentry_long: 'close > 1'", "Unknown timeframe 'H2'"),
        ("name: x\nexit: {}", "needs entry_long and/or entry_short"),
        ("name: Bad-Name\nentry_long: 'close > 1'", "snake_case"),
        (
            "name: x\ntimeframe: D1\nconfirm_timeframes: [H4]\nentry_long: 'close > 1'",
            "must be higher",
        ),
        ("name: x\nentry_long: 'close >'", "entry_long: Unexpected"),
        ("name: x\nentry_long: 'RSI(length=0) > 1'", "length"),
        ("name: x\nentry_long: {all: []}", "non-empty list"),
        ("name: x\nentry_long: {maybe: ['close > 1']}", "unknown block 'maybe'"),
        ("name: x\nentry_long: 'close > 1'\nexit: {stop_loss: {pct: 1, atr: 2}}", "exactly one"),
        ("name: x\nentry_long: 'close > 1'\nexit: {stop_loss: {pctt: 1}}", "pctt"),
        ("name: x\nentry_long: 'close > 1'\nexecution: swap", "execution"),
        ("name: x\nentry_long: 'close > nope'", "Unknown name 'nope'"),
    ],
)
def test_bad_files_fail_with_a_clear_reason(body: str, fragment: str) -> None:
    with pytest.raises((ValueError, ExpressionError, ValidationError), match=fragment):
        build(body)


def test_all_any_not_blocks_and_exits(frames: dict[Timeframe, pd.DataFrame]) -> None:
    cls = build("""
name: blocks
timeframe: D1
entry_long:
  all:
    - any: ["close > EMA(20)", "rising(close, 3)"]
    - not: "close < EMA(100)"
entry_short: "crossunder(close, EMA(20)) and close < EMA(100)"
exit_long: "crossunder(close, EMA(20))"
exit_short: "crossover(close, EMA(20))"
exit:
  trailing_stop: {pct: 8}
""")
    res = run_strategy(cls(), SYNTH, {D1: frames[D1]})
    sides = {t.side for t in res.trades}
    assert sides == {Side.LONG, Side.SHORT}
    reasons = {t.exit_reason for t in res.trades}
    assert ExitReason.SIGNAL in reasons


def test_pattern_entries_use_pattern_levels() -> None:
    from backtestlab.tests.patterns.synth import path

    # a clean double bottom with a breakout
    bars = path([(0, 130), (30, 100), (45, 115), (60, 100), (85, 130), (110, 140)])
    rows = list(bars[["open", "high", "low", "close"]].itertuples(index=False, name=None))
    d = daily(rows)
    cls = build("""
name: db_rule
timeframe: D1
patterns: {double_bottom: {}}
entry_long: "pattern(double_bottom)"
exit:
  stop_loss: {pattern: invalidation}
  target: {pattern: target}
""")
    s = cls()
    assert [p.name for p in s.required_patterns()] == ["double_bottom"]
    res = run_strategy(s, SYNTH, {D1: d})
    (t,) = res.trades
    ev = next(e for e in s.analysis().patterns)  # requirement exists
    assert ev[0] == "double_bottom"
    assert t.exit_reason in (ExitReason.TAKE_PROFIT, ExitReason.END_OF_DATA)
    (sig,) = res.signals
    assert sig.stop_loss is not None
    assert sig.target is not None
    assert sig.stop_loss < 101
    assert sig.target > 125


# --------------------------------------------------------------------------- discovery


@pytest.fixture
def plugin_dir(tmp_path: Path) -> Iterator[Path]:
    d = tmp_path / "plugins"
    d.mkdir()
    registry.add_plugin_dir(d)
    yield d
    registry.remove_plugin_dir(d)
    for name in list(registry.strategies._sources):
        if registry.strategies._sources[name].is_relative_to(tmp_path):
            registry.strategies.unregister(name)


def test_yaml_in_plugin_dir_is_discovered(plugin_dir: Path) -> None:
    (plugin_dir / "my_rule.yaml").write_text("entry_long: 'close > EMA(10)'\n")
    (plugin_dir / "_private.yaml").write_text("not: [valid")
    assert "my_rule" in registry.strategies.names()  # name defaults to the file stem
    assert registry.strategies.source_file("my_rule") == (plugin_dir / "my_rule.yaml").resolve()
    info = registry.strategies.describe("my_rule")
    assert info.summary == "Rule strategy from my_rule.yaml"
    # re-discovery reloads the same file without a duplicate error
    registry.strategies.discover(force=True)
    assert "my_rule" in registry.strategies.names()


def test_duplicate_names_are_reported(plugin_dir: Path) -> None:
    (plugin_dir / "a.yaml").write_text("name: sma_crossover\nentry_long: 'close > 1'\n")
    with pytest.raises(registry.DuplicatePluginError, match="sma_crossover"):
        registry.strategies.discover(force=True)


def test_broken_yaml_names_the_file(plugin_dir: Path) -> None:
    (plugin_dir / "broken.yaml").write_text("entry_long: 'close >>> 1'\n")
    with pytest.raises(registry.PluginLoadError, match=r"broken\.yaml"):
        registry.strategies.discover(force=True)


def test_shipped_yaml_strategy(frames: dict[Timeframe, pd.DataFrame]) -> None:
    path = Path(registry.strategies.source_file("rsi_ema_pullback") or "")
    cls = read_rule_file(path)
    s: Any = registry.strategies.create("rsi_ema_pullback", {"oversold": 35})
    assert s.params.oversold == 35
    assert cls.spec.name == "rsi_ema_pullback"
    plan = TimeframePlan.for_strategy(s, D1)
    res = run_strategy(s, SYNTH, {tf: frames[tf] for tf in plan.all})
    assert res.bars > 0


LIMIT_RULES = """
name: limit_entry
timeframe: D1
params:
  wait: {default: 3, min: 1, max: 10, step: 1}
entry_long: "close > EMA(20)"
entry_limit: "low - 1"
entry_limit_bars: wait
exit:
  stop_loss: {level: "low - 3"}
  target: {rr: 2}
"""


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        (
            "name: x\nentry_short: 'close > 1'\nentry_limit: 'low'",
            "entry_limit needs entry_long",
        ),
        ("name: x\nentry_long: 'close > 1'\nentry_limit: 'low'\nentry_limit_bars: n", "'n'"),
        ("name: x\nentry_long: 'close > 1'\nentry_limit: 'low +'", "entry_limit: Unexpected"),
        ("name: x\nentry_long: 'close > 1'\nexit: {stop_loss: {level: 'x', pct: 1}}", "exactly"),
    ],
)
def test_bad_limit_and_level_specs_fail_clearly(body: str, fragment: str) -> None:
    with pytest.raises((ValueError, ExpressionError, ValidationError), match=fragment):
        build(body)


def test_limit_entries_and_level_stops_are_read_on_the_signal_bar(
    frames: dict[Timeframe, pd.DataFrame],
) -> None:
    cls = build(LIMIT_RULES)
    strategy = cls.from_config({"wait": 4})
    assert strategy.limit_bars == 4
    assert not any(isinstance(r, AtrStop) for r in strategy.exits())  # the level is no rule
    bars = frames[D1]
    res = run_strategy(strategy, SYNTH, {D1: bars})
    entries = [s for s in res.signals if s.side is Side.LONG]
    assert entries
    for sig in entries:
        bar = bars.loc[pd.Timestamp(sig.timestamp)]
        assert sig.order_type.value == "LIMIT"
        assert sig.price == pytest.approx(bar["low"] - 1)
        assert sig.stop_loss == pytest.approx(bar["low"] - 3)
        assert sig.valid_bars == 4
    assert res.trades, "some limits should be reached on synthetic cycles"
