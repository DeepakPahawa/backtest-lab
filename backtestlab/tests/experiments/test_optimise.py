"""Grid / random / Optuna search with a fake evaluator (no backtests)."""

from __future__ import annotations

from typing import Any

import pytest

from backtestlab.experiments.optimise import (
    InvalidParamsError,
    SearchSpace,
    edge,
    objective_value,
    run_search,
)
from backtestlab.experiments.spec import SearchSettings, SpecError

SPACE = SearchSpace({"mode": "x"}, {"a": [1, 2, 3, 4], "b": [10, 20, 30]})


def fake(params: dict[str, Any]) -> dict[str, Any]:
    """Expectancy peaks at a=3, b=20; trade count grows with b."""
    score = 100 - 30 * abs(params["a"] - 3) - abs(params["b"] - 20)
    return {"trades": params["b"], "expectancy": float(score)}


def test_grid_picks_best_eligible_and_keeps_fixed_params() -> None:
    seen: list[dict[str, Any]] = []

    def ev(p: dict[str, Any]) -> dict[str, Any]:
        seen.append(p)
        return fake(p)

    res = run_search(SPACE, SearchSettings(min_trades=1), ev)
    assert len(res.trials) == 12
    assert all(p["mode"] == "x" for p in seen)
    assert res.best is not None
    assert res.best.params == {"a": 3, "b": 20}
    assert res.n_eligible == 12


def test_min_trades_excludes_thin_params() -> None:
    res = run_search(SPACE, SearchSettings(min_trades=25), fake)
    assert res.best is not None
    assert res.best.params["b"] == 30  # b=20 would score higher but has only 20 trades
    assert res.n_eligible == 4
    none = run_search(SPACE, SearchSettings(min_trades=99), fake)
    assert none.best is None


def test_ties_prefer_more_trades() -> None:
    res = run_search(
        SearchSpace({}, {"a": [1, 2]}),
        SearchSettings(min_trades=1),
        lambda p: {"trades": 10 * p["a"], "expectancy": 5.0},
    )
    assert res.best is not None
    assert res.best.params == {"a": 2}


def test_grid_refuses_a_huge_grid() -> None:
    big = SearchSpace({}, {"a": list(range(30)), "b": list(range(30))})
    with pytest.raises(SpecError, match="method: random"):
        run_search(big, SearchSettings(max_combinations=100), fake)


def test_random_is_seeded_and_bounded() -> None:
    s = SearchSettings(method="random", samples=5, seed=7, min_trades=1)
    a, b = run_search(SPACE, s, fake), run_search(SPACE, s, fake)
    assert [t.params for t in a.trials] == [t.params for t in b.trials]
    assert len(a.trials) == 5
    other = run_search(SPACE, s.model_copy(update={"seed": 8}), fake)
    assert [t.params for t in other.trials] != [t.params for t in a.trials]


def test_invalid_combos_are_counted_not_fatal() -> None:
    def ev(p: dict[str, Any]) -> dict[str, Any]:
        if p["a"] == 2:
            raise InvalidParamsError("nope")
        return fake(p)

    res = run_search(SPACE, SearchSettings(min_trades=1), ev)
    assert res.invalid == 3
    assert len(res.trials) == 9


def test_optuna_search_finds_the_peak() -> None:
    pytest.importorskip("optuna")
    s = SearchSettings(method="optuna", samples=25, seed=1, min_trades=1)
    res = run_search(SPACE, s, fake)
    assert res.best is not None
    assert res.best.params["a"] == 3
    keys = [tuple(t.params.items()) for t in res.trials]
    assert len(keys) == len(set(keys))  # repeated suggestions are not re-evaluated


def test_objective_helpers() -> None:
    assert objective_value({"profit_factor": None, "wins": 4}, "profit_factor") == 99.0
    assert objective_value({"profit_factor": None, "wins": 0}, "profit_factor") is None
    assert objective_value({"profit_factor": float("nan")}, "profit_factor") is None
    assert objective_value({"expectancy": -3.0}, "expectancy") == -3.0
    assert edge("profit_factor", 1.4) == pytest.approx(0.4)
    assert edge("expectancy", 7.0) == 7.0
    assert edge("expectancy", None) is None
