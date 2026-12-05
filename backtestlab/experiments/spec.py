"""Experiment spec: strategies x universes x timeframes x parameter grid, plus the optimisation
and robustness settings. A spec is YAML (``backtestlab experiment run spec.yaml``)::

    experiment:
      name: sectoral-sweep
      start: 2019-01-01
      end: 2024-12-31
      strategies:
        - name: sma_crossover
          grid: { fast: [10, 20, 30], slow: { low: 40, high: 100, step: 20 }, ma: [sma, ema] }
          constraints: ["fast < slow"]
        - rsi_mean_reversion            # defaults, no search
        - { name: mtf_trend_pullback, grid: auto }   # the strategy's declared search space
        - "*"                           # every other registered strategy, with defaults
      universes:
        - { each: sectoral_indices }    # one universe per NIFTY sectoral index
        - { name: top50, symbol_list: NIFTY50 }
      timeframes: [1H, 4H, 1D, 1W, 1M]
      search: { method: grid, objective: expectancy, min_trades: 30 }
      split: { oos_fraction: 0.3 }
      walk_forward: { in_sample_months: 24, out_of_sample_months: 6 }
      monte_carlo: { runs: 1000 }

The spec's hash identifies the experiment; each job (one strategy x universe x timeframe) has
its own config hash (see :mod:`backtestlab.experiments.plan`).
"""

from __future__ import annotations

import ast
import hashlib
import json
import operator
import re
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from backtestlab.core.enums import Exchange
from backtestlab.core.timeframe import Timeframe

SPEC_VERSION = 1
"""Bumped when the meaning of a job's results changes, so stale cached jobs are not reused."""

OBJECTIVES = ("expectancy", "expectancy_r", "profit_factor", "success_rate", "net_pnl")
"""Metrics the search can maximise (names from ``results.metrics.trade_stats``)."""

BROAD_INDICES = frozenset(
    {
        "NIFTY 50",
        "NIFTY NEXT 50",
        "NIFTY 100",
        "NIFTY 200",
        "NIFTY 500",
        "NIFTY MIDCAP 100",
        "NIFTY MIDCAP 150",
        "NIFTY MIDCAP SELECT",
        "NIFTY SMALLCAP 250",
    }
)
"""Every other bundled index is sectoral / thematic (``each: sectoral_indices``)."""

Method = Literal["grid", "random", "optuna"]


class SpecError(ValueError):
    pass


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------- strategies


class StrategyEntry(_M):
    name: str
    params: dict[str, JsonValue] = Field(default_factory=dict)
    """Fixed overrides of the strategy's defaults (not searched)."""
    grid: Literal["auto"] | dict[str, JsonValue] | None = None
    """Params to search: ``{param: [values] | {low, high, step} | {choices: [...]}}``, or
    ``auto`` for every param the strategy declares an optimisation range for."""
    constraints: list[str] = Field(default_factory=list)
    """Combos to keep, e.g. ``fast < slow`` (a tiny safe expression over the param names)."""

    @model_validator(mode="before")
    @classmethod
    def _bare_name(cls, data: Any) -> Any:
        return {"name": data} if isinstance(data, str) else data

    @field_validator("constraints")
    @classmethod
    def _parse(cls, v: list[str]) -> list[str]:
        for expr in v:
            compile_constraint(expr)
        return v


_OPS: dict[type, Any] = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


_ALLOWED_NODES = (
    ast.Expression,
    ast.Compare,
    ast.BoolOp,
    ast.UnaryOp,
    ast.BinOp,
    ast.Name,
    ast.Constant,
    ast.Load,
    ast.And,
    ast.Or,
    ast.Not,
    ast.USub,
)


def compile_constraint(expr: str) -> ast.Expression:
    """Parse a constraint, allowing only names, numbers / strings, arithmetic, comparisons,
    ``and`` / ``or`` / ``not``. Never ``eval``-ed."""
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Bad constraint {expr!r}: {exc.msg}") from exc
    for node in ast.walk(tree):
        ok = isinstance(node, (*_ALLOWED_NODES, *_OPS))
        if not ok:
            raise ValueError(f"Bad constraint {expr!r}: {type(node).__name__} is not allowed")
    return tree


def constraint_names(tree: ast.Expression) -> set[str]:
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}


def eval_constraint(tree: ast.Expression, values: Mapping[str, Any]) -> bool:
    def go(node: ast.AST) -> Any:  # noqa: PLR0911
        if isinstance(node, ast.Expression):
            return go(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return values[node.id]
        if isinstance(node, ast.UnaryOp):
            v = go(node.operand)
            return (not v) if isinstance(node.op, ast.Not) else -v
        if isinstance(node, ast.BinOp):
            return _OPS[type(node.op)](go(node.left), go(node.right))
        if isinstance(node, ast.BoolOp):
            vals = (go(v) for v in node.values)
            return all(vals) if isinstance(node.op, ast.And) else any(vals)
        if isinstance(node, ast.Compare):
            left = go(node.left)
            for op, right_node in zip(node.ops, node.comparators, strict=True):
                right = go(right_node)
                if not _OPS[type(op)](left, right):
                    return False
                left = right
            return True
        raise ValueError(f"unsupported node {type(node).__name__}")  # pragma: no cover

    return bool(go(tree))


# --------------------------------------------------------------------------- universes


class UniverseRef(_M):
    """One universe (a symbol set backtested together), or a generator of several.

    Pick one source: ``index`` (NSE index constituents), ``industry`` / ``sector`` (optionally
    narrowed by ``index``), ``symbols``, ``symbol_list`` (a symbol-list file such as ``NIFTY50``),
    or ``each``: ``sectoral_indices`` (one universe per sectoral index), ``indices`` (one per
    index in ``of``) or ``industries`` (one per industry among the members of the index
    ``of``).
    """

    name: str | None = None
    index: str | None = None
    industry: str | None = None
    sector: str | None = None
    symbols: list[str] = Field(default_factory=list)
    symbol_list: str | None = None
    each: Literal["sectoral_indices", "indices", "industries"] | None = None
    of: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    max_symbols: int | None = Field(default=None, ge=1)
    """Keep the first N symbols alphabetically (quick runs)."""

    @model_validator(mode="after")
    def _check(self) -> Self:
        sources = [
            bool(self.index and not (self.industry or self.sector)),
            bool(self.industry or self.sector),
            bool(self.symbols),
            bool(self.symbol_list),
            bool(self.each),
        ]
        if sum(sources) != 1:
            raise ValueError(
                "A universe needs exactly one source: index, industry / sector, symbols, "
                "symbol_list or each"
            )
        if self.each == "industries" and not self.of:
            raise ValueError("each: industries needs `of:` (an index name)")
        if self.each == "indices" and not self.of:
            raise ValueError("each: indices needs `of:` (index names)")
        if self.each is None and not self.name and not (self.index or self.symbol_list):
            raise ValueError("Give this universe a `name`")
        return self


# --------------------------------------------------------------------------- settings


class SearchSettings(_M):
    method: Method = "grid"
    objective: Literal["expectancy", "expectancy_r", "profit_factor", "success_rate", "net_pnl"] = (
        "expectancy"
    )
    min_trades: int = Field(default=30, ge=1)
    """A param set must trade at least this much in-sample to be picked."""
    samples: int = Field(default=50, ge=1)
    """Random / Optuna: param sets to try."""
    seed: int = 0
    max_combinations: int = Field(default=500, ge=1)
    """Grid search refuses a larger grid (use ``method: random``)."""


class SplitSettings(_M):
    oos_fraction: float = Field(default=0.3, gt=0.05, lt=0.9)
    oos_start: date | None = None
    """Explicit first out-of-sample day (overrides ``oos_fraction``)."""


class WalkForwardSettings(_M):
    enabled: bool = True
    in_sample_months: int = Field(default=24, ge=1)
    out_of_sample_months: int = Field(default=6, ge=1)
    anchored: bool = False
    """Anchored: every in-sample window starts at the experiment start (expanding)."""


class MonteCarloSettings(_M):
    enabled: bool = True
    runs: int = Field(default=1000, ge=10, le=100_000)
    trades: Literal["oos", "is", "all"] = "oos"
    """Which trades to shuffle: out-of-sample (default), in-sample, or both."""
    seed: int = 0


class HeatmapSettings(_M):
    params: list[str] = Field(default_factory=list, max_length=2)
    """Axes of the parameter-stability heatmap (default: the first two searched params)."""


class Thresholds(_M):
    """When a result is flagged. Everything is a plain number, tune per experiment."""

    min_oos_trades: int = Field(default=30, ge=1)
    """Fewer decided out-of-sample trades than this: ``low_sample_oos``."""
    min_oos_decided: int = Field(default=10, ge=1)
    """Below this the OOS sample is too small to call a result overfit (``LOW SAMPLE``)."""
    max_success_drop_pts: float = Field(default=15.0, ge=0)
    """OOS success rate this many points under IS: ``oos_success_drop``."""
    min_wfa_efficiency: float = Field(default=0.5, ge=0)
    """Walk-forward OOS edge / IS edge below this: ``wfa_low_efficiency``."""
    min_wfa_consistency: float = Field(default=0.5, ge=0, le=1)
    """Share of walk-forward windows with a positive OOS edge below this: ``wfa_inconsistent``."""
    min_neighbour_ratio: float = Field(default=0.5, ge=0)
    """Neighbouring params' edge / best's edge below this: ``unstable_params``."""
    mc_dd_p95_limit_pct: float = Field(default=40.0, gt=0)
    """Monte Carlo 95th-percentile max drawdown above this: ``mc_drawdown_risk``."""


# --------------------------------------------------------------------------- the spec


_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class ExperimentSpec(_M):
    name: str
    start: date
    end: date
    exchange: Exchange = Exchange.NSE
    strategies: list[StrategyEntry]
    universes: list[UniverseRef]
    timeframes: list[str] = Field(default_factory=lambda: ["1D"])
    engine: dict[str, JsonValue] = Field(default_factory=dict)
    """``EngineConfig`` fields (costs, slippage, sizer, ...), as in a ``backtest run`` config."""
    fast: bool = True
    """Use the vectorised path when a strategy supports it (same trades, much faster)."""
    search: SearchSettings = Field(default_factory=SearchSettings)
    split: SplitSettings = Field(default_factory=SplitSettings)
    walk_forward: WalkForwardSettings = Field(default_factory=WalkForwardSettings)
    monte_carlo: MonteCarloSettings = Field(default_factory=MonteCarloSettings)
    heatmap: HeatmapSettings = Field(default_factory=HeatmapSettings)
    thresholds: Thresholds = Field(default_factory=Thresholds)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not _NAME.match(v):
            raise ValueError("name may use letters, digits, '_', '-' and '.' only")
        return v

    @field_validator("timeframes")
    @classmethod
    def _timeframes(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for text in v:
            tf = Timeframe.parse(str(text))  # raises with the valid list
            if tf.value not in out:
                out.append(tf.value)
        if not out:
            raise ValueError("Give at least one timeframe")
        return out

    @field_validator("strategies", "universes")
    @classmethod
    def _nonempty(cls, v: list[Any]) -> list[Any]:
        if not v:
            raise ValueError("must not be empty")
        return v

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        o = self.split.oos_start
        if o is not None and not (self.start < o < self.end):
            raise ValueError("split.oos_start must lie between start and end")
        return self

    # ------------------------------------------------------------------ loading

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExperimentSpec:
        if "experiment" in data and len(data) == 1:
            data = data["experiment"]
        return cls.model_validate(dict(data))

    @classmethod
    def from_yaml(cls, text: str) -> ExperimentSpec:
        loaded = yaml.safe_load(text) or {}
        if not isinstance(loaded, dict):
            raise SpecError("An experiment spec must be a YAML mapping")
        return cls.from_dict(loaded)

    @classmethod
    def load(cls, path: str | Path) -> ExperimentSpec:
        return cls.from_yaml(Path(path).read_text())

    def timeframe_list(self) -> list[Timeframe]:
        return [Timeframe(t) for t in self.timeframes]

    def spec_hash(self) -> str:
        return stable_hash({"v": SPEC_VERSION, "spec": self.model_dump(mode="json")})

    def experiment_id(self) -> str:
        """Deterministic: re-running the same spec resumes the same experiment."""
        return f"{self.name}-{self.spec_hash()[:8]}"


def stable_hash(payload: Any) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()
