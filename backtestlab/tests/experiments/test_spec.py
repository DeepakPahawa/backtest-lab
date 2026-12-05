"""Experiment spec parsing, grids and constraints."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from backtestlab.experiments.optimise import SearchSpace, build_space, dim_values
from backtestlab.experiments.spec import (
    ExperimentSpec,
    SpecError,
    StrategyEntry,
    compile_constraint,
    eval_constraint,
)
from backtestlab.strategies.sma_crossover import SmaCrossover

BASE = """
experiment:
  name: t
  start: 2022-01-01
  end: 2023-12-31
  strategies: [sma_crossover, {name: rsi_mean_reversion, params: {length: 10}}]
  universes: [{index: NIFTY IT}, {name: mine, symbols: [TCS]}, {each: sectoral_indices}]
  timeframes: [1H, 4H, 1D, 1W, 1M]
"""


def test_parses_bare_strategies_universes_and_all_timeframes() -> None:
    spec = ExperimentSpec.from_yaml(BASE)
    assert [s.name for s in spec.strategies] == ["sma_crossover", "rsi_mean_reversion"]
    assert spec.strategies[1].params == {"length": 10}
    assert spec.timeframes == ["1H", "4H", "1D", "1W", "1M"]
    assert spec.start == date(2022, 1, 1)
    assert spec.search.method == "grid"


def test_two_hour_timeframe_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Unknown timeframe"):
        ExperimentSpec.from_yaml(BASE.replace("[1H, 4H", "[2H, 4H"))


def test_hash_is_stable_and_changes_with_settings() -> None:
    a = ExperimentSpec.from_yaml(BASE)
    assert a.spec_hash() == ExperimentSpec.from_yaml(BASE).spec_hash()
    assert a.experiment_id().startswith("t-")
    b = ExperimentSpec.from_yaml(BASE + "  search: {objective: profit_factor}\n")
    assert a.spec_hash() != b.spec_hash()


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ("  end: 2021-01-01\n", "end must be after start"),
        ("  split: {oos_start: 2030-01-01}\n", "oos_start must lie between"),
        ("  search: {method: annealing}\n", "method"),
        ("  bogus: 1\n", "bogus"),
    ],
)
def test_bad_specs(patch: str, message: str) -> None:
    text = BASE.replace("  end: 2023-12-31\n", "") if patch.startswith("  end") else BASE
    with pytest.raises(ValidationError, match=message):
        ExperimentSpec.from_yaml(text + patch)


@pytest.mark.parametrize(
    "universe",
    [{}, {"index": "NIFTY IT", "symbols": ["TCS"]}, {"each": "industries"}, {"symbols": ["TCS"]}],
)
def test_universe_needs_one_source(universe: dict[str, object]) -> None:
    from backtestlab.experiments.spec import UniverseRef

    with pytest.raises(ValidationError):
        UniverseRef.model_validate(universe)


def test_constraints_are_safe_and_evaluated() -> None:
    tree = compile_constraint("fast < slow and ma != 'sma'")
    assert eval_constraint(tree, {"fast": 5, "slow": 30, "ma": "ema"})
    assert not eval_constraint(tree, {"fast": 50, "slow": 30, "ma": "ema"})
    for evil in ("__import__('os').system('x')", "fast.real", "[1][0]", "fast if 1 else 2"):
        with pytest.raises(ValueError, match="Bad constraint"):
            compile_constraint(evil)


def test_dim_values_forms() -> None:
    assert dim_values("a", [1, 2]) == [1, 2]
    assert dim_values("a", {"low": 10, "high": 30, "step": 10}) == [10, 20, 30]
    assert dim_values("a", {"choices": ["x", "y"]}) == ["x", "y"]
    with pytest.raises(SpecError):
        dim_values("a", {"low": 1})


def test_build_space_grid_auto_fixed_and_unknown() -> None:
    entry = StrategyEntry(name="sma_crossover", grid="auto", params={"allow_short": True})
    space = build_space(entry, SmaCrossover.params_model)
    assert set(space.dims) == {"fast", "slow", "ma", "atr_stop"}
    assert space.fixed == {"allow_short": True}
    fixed_wins = StrategyEntry(name="sma_crossover", grid="auto", params={"fast": 7})
    assert "fast" not in build_space(fixed_wins, SmaCrossover.params_model).dims
    with pytest.raises(SpecError, match="not a param"):
        build_space(StrategyEntry(name="s", grid={"nope": [1]}), SmaCrossover.params_model)
    with pytest.raises(SpecError, match="unknown param"):
        build_space(StrategyEntry(name="s", params={"nope": 1}), SmaCrossover.params_model)
    with pytest.raises(SpecError, match="constraint"):
        build_space(
            StrategyEntry(name="s", grid={"fast": [1]}, constraints=["fast < bogus"]),
            SmaCrossover.params_model,
        )


def test_search_space_constraints_and_sampling() -> None:
    space = SearchSpace(
        {"allow_short": False},
        {"fast": [5, 10, 40], "slow": [30, 50]},
        ("fast < slow",),
    )
    combos = space.combos()
    assert all(c["fast"] < c["slow"] for c in combos)
    assert len(combos) == 5
    assert space.size == 6
    a, b = space.sample(3, seed=1), space.sample(3, seed=1)
    assert a == b
    assert len({tuple(c.items()) for c in a}) == 3
    assert space.sample(99, seed=1).__len__() == 5
    assert SearchSpace().combos() == [{}]
    big = SearchSpace({}, {"a": list(range(200)), "b": list(range(200))})
    sample = big.sample(25, seed=3)
    assert len({tuple(c.items()) for c in sample}) == 25


def test_timeframe_names_and_aliases() -> None:
    spec = ExperimentSpec.from_yaml(
        BASE.replace("[1H, 4H, 1D, 1W, 1M]", "[H1, H4, D1, W1, MN1, 1D]")
    )
    assert spec.timeframes == ["1H", "4H", "1D", "1W", "1M"]


def test_the_documented_example_spec_is_valid() -> None:
    from pathlib import Path

    path = Path(__file__).parents[3] / "docs" / "examples" / "sectoral_sweep.yaml"
    spec = ExperimentSpec.load(path)
    assert spec.timeframes == ["1H", "4H", "1D", "1W", "1M"]
    assert [s.name for s in spec.strategies] == ["sma_crossover", "rsi_mean_reversion", "*"]
    assert spec.universes[0].each == "sectoral_indices"
