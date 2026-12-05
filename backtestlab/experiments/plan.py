"""Expand a spec into jobs: strategies x universes x timeframes, each with a config hash.

The hash covers everything that can change a job's result: strategy code + version, fixed
params, the search space, the universe's symbols, timeframe, period, engine settings and every
search / robustness / threshold setting. Same hash = same answer, so a finished job with that
hash is reused instead of recomputed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from backtestlab.core import registry
from backtestlab.core.interfaces import Strategy
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.sector_map import SectorMap
from backtestlab.engine.backtester import EngineConfig
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.experiments.optimise import SearchSpace, build_space
from backtestlab.experiments.spec import (
    SPEC_VERSION,
    ExperimentSpec,
    SpecError,
    StrategyEntry,
    stable_hash,
)
from backtestlab.experiments.universes import resolve_universes
from backtestlab.results.store import strategy_code_hash
from backtestlab.sdk.execution import ExecutionSpec


@dataclass(frozen=True)
class JobPlan:
    key: str
    strategy: str
    universe: str
    timeframe: str
    symbols: tuple[str, ...]
    space: SearchSpace
    config_hash: str
    skip_reason: str | None = None
    """Set when the combination cannot run (e.g. a strategy fixed to another timeframe)."""

    @property
    def n_combos(self) -> int:
        return self.space.size


@dataclass
class ExperimentPlan:
    spec: ExperimentSpec
    jobs: list[JobPlan]
    notes: list[str]

    @property
    def runnable(self) -> list[JobPlan]:
        return [j for j in self.jobs if j.skip_reason is None]


def job_key(strategy: str, universe: str, timeframe: str) -> str:
    return f"{strategy}|{universe}|{timeframe}"


def expand_strategies(entries: list[StrategyEntry]) -> list[StrategyEntry]:
    """``name: "*"`` becomes every registered strategy (defaults, or ``grid: auto``); a strategy
    named explicitly keeps its own entry."""
    explicit = {e.name for e in entries if e.name != "*"}
    out: list[StrategyEntry] = []
    for e in entries:
        if e.name != "*":
            out.append(e)
            continue
        if e.params or e.constraints or isinstance(e.grid, dict):
            raise SpecError(
                'strategy "*" runs every strategy; only `grid: auto` may accompany it '
                "(name strategies explicitly to give them params)"
            )
        out.extend(
            e.model_copy(update={"name": n})
            for n in registry.strategies.names()
            if n not in explicit
        )
    return out


def _instance(name: str, params: dict[str, object]) -> Strategy[Any]:
    try:
        return registry.strategies.create(name, params)
    except ValidationError as exc:
        msgs = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'params'}: {e['msg']}" for e in exc.errors()
        )
        raise SpecError(f"{name}: invalid params: {msgs}") from exc


def build_plan(spec: ExperimentSpec, sectors: SectorMap, data_dir: Path) -> ExperimentPlan:
    """Resolve universes and strategies and list every job (skipped ones included)."""
    try:
        cfg = EngineConfig.model_validate(spec.engine)
    except ValidationError as exc:
        raise SpecError(
            "Invalid engine settings: "
            + "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        ) from exc
    universes = resolve_universes(spec.universes, sectors, data_dir, spec.end)
    notes = [f"{u.name}: {n}" for u in universes for n in u.notes]
    for u in universes:
        if not u.symbols:
            notes.append(f"{u.name}: no symbols")
    strategies = []
    for entry in expand_strategies(spec.strategies):
        try:
            cls = registry.strategies.get(entry.name)
        except registry.RegistryError as exc:
            raise SpecError(str(exc)) from exc
        inst = _instance(entry.name, dict(entry.params))
        strategies.append((entry, inst, build_space(entry, cls.params_model), cls))
    jobs: list[JobPlan] = []
    for entry, inst, space, _cls in strategies:
        code = strategy_code_hash(inst)
        spec_ex = ExecutionSpec.parse(inst.default_execution)
        for u in universes:
            if not u.symbols:
                continue
            for tf in spec.timeframe_list():
                reason = _skip_reason(inst, tf, spec_ex)
                key = job_key(entry.name, u.name, tf.value)
                digest = stable_hash(
                    {
                        "v": SPEC_VERSION,
                        "strategy": entry.name,
                        "version": inst.version,
                        "code": code,
                        "fixed": space.fixed,
                        "defaults": space.defaults,
                        "dims": space.dims,
                        "constraints": list(space.constraints),
                        "symbols": list(u.symbols),
                        "timeframe": tf.value,
                        "start": spec.start.isoformat(),
                        "end": spec.end.isoformat(),
                        "exchange": spec.exchange.value,
                        "engine": cfg.model_dump(mode="json"),
                        "fast": spec.fast,
                        "search": spec.search.model_dump(mode="json"),
                        "split": spec.split.model_dump(mode="json"),
                        "walk_forward": spec.walk_forward.model_dump(mode="json"),
                        "monte_carlo": spec.monte_carlo.model_dump(mode="json"),
                        "heatmap": spec.heatmap.model_dump(mode="json"),
                        "thresholds": spec.thresholds.model_dump(mode="json"),
                    }
                )
                jobs.append(
                    JobPlan(
                        key, entry.name, u.name, tf.value, tuple(u.symbols), space, digest, reason
                    )
                )
    if not jobs:
        raise SpecError("The experiment matrix is empty (no universe has symbols)")
    return ExperimentPlan(spec, jobs, notes)


def _skip_reason(strategy: Strategy[Any], tf: Timeframe, execution: ExecutionSpec) -> str | None:
    if execution.type != "same":
        return f"derivative execution ({execution.describe()}) is not supported in experiments"
    fixed = strategy.primary_timeframe()
    if fixed is not None and fixed != tf:
        return f"strategy is fixed to {fixed.value}"
    try:
        TimeframePlan.for_strategy(strategy, tf)
    except ValueError as exc:
        return str(exc)
    return None
