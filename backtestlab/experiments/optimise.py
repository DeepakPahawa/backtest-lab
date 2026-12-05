"""Parameter search: the space (from a spec's grid or a strategy's declared ranges), the
objective, and grid / random / Optuna search over it.

A search never sees out-of-sample data: the caller hands it an ``evaluate(params)`` that runs
the strategy on the in-sample window and returns trade statistics.
"""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from backtestlab.core.interfaces import Params, SearchDim
from backtestlab.experiments.spec import (
    SearchSettings,
    SpecError,
    StrategyEntry,
    compile_constraint,
    constraint_names,
    eval_constraint,
)

Stats = Mapping[str, Any]
Evaluate = Callable[[dict[str, Any]], Stats]

PF_CAP = 99.0
"""Profit factor with no losing trade is infinite; cap it so it sorts and averages."""


# --------------------------------------------------------------------------- objective


def objective_value(stats: Stats, objective: str) -> float | None:
    """The metric to maximise, or ``None`` when it cannot be computed (no trades, ...)."""
    v = stats.get(objective)
    if objective == "profit_factor" and v is None and (stats.get("wins") or 0) > 0:
        return PF_CAP
    if v is None:
        return None
    f = float(v)
    if math.isnan(f):
        return None
    return min(f, PF_CAP) if objective == "profit_factor" else f


def edge(objective: str, value: float | None) -> float | None:
    """The objective measured from break-even, so ratios between edges make sense: profit
    factor 1.0 is no edge; for the others zero is."""
    if value is None:
        return None
    return value - 1.0 if objective == "profit_factor" else value


def eligible(stats: Stats, objective: str, min_trades: int) -> bool:
    return (
        int(stats.get("trades") or 0) >= min_trades
        and objective_value(stats, objective) is not None
    )


# --------------------------------------------------------------------------- the space


@dataclass(frozen=True)
class SearchSpace:
    """Discrete dimensions + fixed params + constraints."""

    fixed: dict[str, Any] = field(default_factory=dict)
    dims: dict[str, list[Any]] = field(default_factory=dict)
    constraints: tuple[str, ...] = ()
    defaults: dict[str, Any] = field(default_factory=dict)
    """The strategy's default params: what a constraint sees for a param that is neither fixed
    nor searched."""

    @property
    def size(self) -> int:
        """Combinations before constraints."""
        return math.prod(len(v) for v in self.dims.values()) if self.dims else 1

    def _ok(self, combo: Mapping[str, Any], trees: Sequence[Any]) -> bool:
        merged = {**self.defaults, **self.fixed, **combo}
        return all(eval_constraint(t, merged) for t in trees)

    def combos(self) -> list[dict[str, Any]]:
        """Every combination that passes the constraints (just ``{}`` with no dims)."""
        trees = [compile_constraint(c) for c in self.constraints]
        names = list(self.dims)
        out = [
            dict(zip(names, vals, strict=True))
            for vals in itertools.product(*(self.dims[n] for n in names))
        ]
        return [c for c in out if self._ok(c, trees)]

    def sample(self, n: int, seed: int) -> list[dict[str, Any]]:
        """Up to ``n`` distinct combinations, uniformly at random, constraints respected."""
        if self.size <= max(n * 4, 1000):
            allc = self.combos()
            rng = random.Random(seed)
            rng.shuffle(allc)
            return allc[:n]
        trees = [compile_constraint(c) for c in self.constraints]
        rng = random.Random(seed)
        seen: set[tuple[Any, ...]] = set()
        out: list[dict[str, Any]] = []
        names = list(self.dims)
        attempts = 0
        while len(out) < n and attempts < n * 200:
            attempts += 1
            combo = {k: rng.choice(self.dims[k]) for k in names}
            key = tuple(combo[k] for k in names)
            if key in seen:
                continue
            seen.add(key)
            if self._ok(combo, trees):
                out.append(combo)
        return out

    def full(self, combo: Mapping[str, Any]) -> dict[str, Any]:
        return {**self.fixed, **combo}


def dim_values(name: str, raw: Any) -> list[Any]:
    """Grid values from a list, ``{low, high, step}`` or ``{choices: [...]}``."""
    if isinstance(raw, list):
        vals = list(raw)
    elif isinstance(raw, dict) and "choices" in raw:
        vals = list(raw["choices"])
    elif isinstance(raw, dict) and {"low", "high", "step"} <= set(raw):
        vals = SearchDim(name, low=raw["low"], high=raw["high"], step=raw["step"]).values()
    else:
        raise SpecError(
            f"grid.{name}: give a list of values, {{low, high, step}} or {{choices: [...]}}"
        )
    if not vals:
        raise SpecError(f"grid.{name} has no values")
    return vals


def build_space(entry: StrategyEntry, params_model: type[Params]) -> SearchSpace:
    """The search space of one strategy entry; unknown params are an error, not ignored."""
    known = set(params_model.model_fields)
    for k in entry.params:
        if k not in known:
            raise SpecError(
                f"{entry.name}: unknown param {k!r} (known: {', '.join(sorted(known))})"
            )
    dims: dict[str, list[Any]] = {}
    if entry.grid == "auto":
        dims = {k: d.values() for k, d in params_model.search_space().items()}
    elif isinstance(entry.grid, dict):
        for k, raw in entry.grid.items():
            if k not in known:
                raise SpecError(
                    f"{entry.name}: grid param {k!r} is not a param (known: "
                    f"{', '.join(sorted(known))})"
                )
            dims[k] = dim_values(k, raw)
    for k in entry.params:
        dims.pop(k, None)  # a fixed value wins over an auto range
    for expr in entry.constraints:
        for n in constraint_names(compile_constraint(expr)):
            if n not in known:
                raise SpecError(f"{entry.name}: constraint {expr!r} names unknown param {n!r}")
    defaults = params_model().model_dump(mode="json")
    return SearchSpace(dict(entry.params), dims, tuple(entry.constraints), defaults)


# --------------------------------------------------------------------------- search


@dataclass
class Trial:
    params: dict[str, Any]
    """Only the searched params (the fixed ones are in the space)."""
    stats: dict[str, Any]
    score: float | None
    eligible: bool


@dataclass
class SearchResult:
    trials: list[Trial]
    best: Trial | None
    invalid: int = 0
    """Combinations the strategy rejected (params validation)."""
    notes: list[str] = field(default_factory=list)

    @property
    def n_eligible(self) -> int:
        return sum(t.eligible for t in self.trials)


class InvalidParamsError(ValueError):
    """Raised by an ``evaluate`` for a combination the strategy refuses."""


def run_search(
    space: SearchSpace,
    settings: SearchSettings,
    evaluate: Evaluate,
    *,
    min_trades: int | None = None,
) -> SearchResult:
    """Evaluate the space with ``settings.method`` and pick the best eligible trial.

    Best = highest objective among trials with at least ``min_trades`` trades (ties: more
    trades, then the earlier trial). ``best`` is ``None`` when no trial qualifies.
    """
    floor = settings.min_trades if min_trades is None else min_trades
    result = SearchResult(trials=[], best=None)
    seen: dict[tuple[Any, ...], Trial] = {}
    names = list(space.dims)

    def run_one(combo: dict[str, Any]) -> Trial | None:
        key = tuple(combo.get(k) for k in names)
        if key in seen:
            return seen[key]
        try:
            stats = dict(evaluate(space.full(combo)))
        except InvalidParamsError:
            result.invalid += 1
            return None
        score = objective_value(stats, settings.objective)
        trial = Trial(dict(combo), stats, score, eligible(stats, settings.objective, floor))
        seen[key] = trial
        result.trials.append(trial)
        return trial

    if settings.method == "grid":
        combos = space.combos()
        if len(combos) > settings.max_combinations:
            raise SpecError(
                f"The grid has {len(combos)} combinations (limit {settings.max_combinations}); "
                "narrow it, raise search.max_combinations, or use search.method: random"
            )
        for c in combos:
            run_one(c)
    elif settings.method == "random":
        for c in space.sample(settings.samples, settings.seed):
            run_one(c)
    else:
        _optuna(space, settings, run_one)
    result.best = pick_best(result.trials)
    return result


def pick_best(trials: Sequence[Trial]) -> Trial | None:
    best: Trial | None = None
    for t in trials:
        if not t.eligible or t.score is None:
            continue
        if best is None or (t.score, t.stats.get("trades", 0)) > (
            best.score or -math.inf,
            best.stats.get("trades", 0),
        ):
            best = t
    return best


def _optuna(
    space: SearchSpace, settings: SearchSettings, run_one: Callable[[dict[str, Any]], Trial | None]
) -> None:
    try:
        import optuna
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise SpecError(
            "search.method: optuna needs the optional dependency: uv sync --extra optuna"
        ) from exc
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    trees = [compile_constraint(c) for c in space.constraints]
    sampler = optuna.samplers.TPESampler(seed=settings.seed)
    study = optuna.create_study(direction="maximize", sampler=sampler)
    worst = -1e9

    def objective(trial: Any) -> float:
        combo = {k: trial.suggest_categorical(k, vals) for k, vals in space.dims.items()}
        if not space._ok(combo, trees):
            raise optuna.TrialPruned
        t = run_one(combo)
        if t is None or not t.eligible or t.score is None:
            return worst
        return t.score

    study.optimize(objective, n_trials=settings.samples)
