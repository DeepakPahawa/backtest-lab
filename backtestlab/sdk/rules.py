"""Declarative YAML rule strategies: one ``*.yaml`` file in ``backtestlab/strategies/`` (or
``PLUGINS_DIR``) is a strategy, no code. Example::

    name: rsi_ema_pullback
    description: Buy RSI(14) recovering from oversold on 4H while the daily trend is up.
    timeframe: H4
    confirm_timeframes: [D1]
    params:
      rsi_len: {default: 14, min: 5, max: 30, step: 1}
      oversold: 30
    entry_long:
      all:
        - "EMA(50, close)[D1] > EMA(200, close)[D1]"
        - "crossover(RSI(rsi_len, close), oversold)"
    exit_long: "RSI(rsi_len) > 70"
    exit:
      stop_loss: { atr: 2.0 }
      target:   { rr: 2.0 }
      time_exit_bars: 20
    execution: same            # or future / option / {type: option, strike: ATM}

Conditions are expressions of :mod:`backtestlab.sdk.expr` (a safe parser, never ``eval``),
or ``all:`` / ``any:`` / ``not:`` blocks of them, nested freely.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import time
from pathlib import Path
from typing import Any, ClassVar, Literal, Self

import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model, model_validator

from backtestlab.core import registry
from backtestlab.core.enums import Side
from backtestlab.core.exits import (
    AtrStop,
    AtrTarget,
    EndOfDayExit,
    ExitRule,
    FixedStop,
    FixedTarget,
    IndicatorExit,
    RiskRewardTarget,
    TimeExit,
    TrailingStop,
)
from backtestlab.core.interfaces import (
    FrameSet,
    IndicatorRequirement,
    Params,
    PatternRequirement,
    Strategy,
    StrategyContext,
    param,
)
from backtestlab.core.models import Signal
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.expr import Analysis, Binary, Evaluator, ExpressionError, Node, Unary, parse

# --------------------------------------------------------------------------- spec


class _Spec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ParamSpec(_Spec):
    default: bool | int | float | str
    min: float | None = None
    max: float | None = None
    step: float | None = None
    choices: list[bool | int | float | str] | None = None
    description: str = ""


class StopSpec(_Spec):
    pct: float | None = Field(default=None, gt=0)
    points: float | None = Field(default=None, gt=0)
    atr: float | None = Field(default=None, gt=0)
    atr_length: int = Field(default=14, ge=1)
    pattern: Literal["invalidation"] | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        _exactly_one(
            "stop_loss", pct=self.pct, points=self.points, atr=self.atr, pattern=self.pattern
        )
        return self


class TargetSpec(_Spec):
    pct: float | None = Field(default=None, gt=0)
    points: float | None = Field(default=None, gt=0)
    atr: float | None = Field(default=None, gt=0)
    rr: float | None = Field(default=None, gt=0)
    atr_length: int = Field(default=14, ge=1)
    pattern: Literal["target"] | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        _exactly_one(
            "target",
            pct=self.pct,
            points=self.points,
            atr=self.atr,
            rr=self.rr,
            pattern=self.pattern,
        )
        return self


class TrailSpec(_Spec):
    pct: float | None = Field(default=None, gt=0)
    points: float | None = Field(default=None, gt=0)
    atr: float | None = Field(default=None, gt=0)
    atr_length: int = Field(default=14, ge=1)
    activate_pct: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one(self) -> Self:
        _exactly_one("trailing_stop", pct=self.pct, points=self.points, atr=self.atr)
        return self


class ExitSpec(_Spec):
    stop_loss: StopSpec | None = None
    target: TargetSpec | None = None
    trailing_stop: TrailSpec | None = None
    time_exit_bars: int | None = Field(default=None, ge=1)
    end_of_day: bool | str = False
    """``true``: flat at each session's last intraday bar; ``"15:15"``: by that time."""

    def end_of_day_time(self) -> time | None:
        if isinstance(self.end_of_day, str):
            return time.fromisoformat(self.end_of_day)
        return None


Condition = str | dict[str, Any]


class RuleSpec(_Spec):
    name: str
    description: str = ""
    version: str = "1.0.0"
    timeframe: Timeframe | None = None
    confirm_timeframes: tuple[Timeframe, ...] = ()
    params: dict[str, ParamSpec | bool | int | float | str] = Field(default_factory=dict)
    entry_long: Condition | None = None
    entry_short: Condition | None = None
    exit_long: Condition | None = None
    exit_short: Condition | None = None
    exit: ExitSpec = Field(default_factory=ExitSpec)
    patterns: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """Detector params by pattern name (``double_bottom: {tolerance_pct: 3}``)."""
    execution: str | dict[str, Any] = "same"
    warmup_bars: int = Field(default=0, ge=0)

    @model_validator(mode="before")
    @classmethod
    def _timeframes(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            if isinstance(data.get("timeframe"), str):
                data["timeframe"] = Timeframe.parse(data["timeframe"])
            ctf = data.get("confirm_timeframes")
            if isinstance(ctf, str):
                ctf = [ctf]
            if isinstance(ctf, list):
                data["confirm_timeframes"] = tuple(
                    Timeframe.parse(t) if isinstance(t, str) else t for t in ctf
                )
        return data

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not re.match(r"^[a-z][a-z0-9_]*$", self.name):
            raise ValueError(f"name {self.name!r} must be snake_case (a-z, 0-9, _)")
        if self.entry_long is None and self.entry_short is None:
            raise ValueError("needs entry_long and/or entry_short")
        if self.timeframe is not None:
            for tf in self.confirm_timeframes:
                if not tf.is_higher_than(self.timeframe):
                    raise ValueError(
                        f"confirm timeframe {tf.name} must be higher than {self.timeframe.name}"
                    )
        return self


def _exactly_one(what: str, **options: Any) -> None:
    given = [k for k, v in options.items() if v is not None]
    if len(given) != 1:
        raise ValueError(
            f"{what} needs exactly one of {', '.join(options)} (got {given or 'none'})"
        )


# --------------------------------------------------------------------------- conditions


def parse_condition(cond: Condition, where: str) -> Node:
    """A condition (string or ``all`` / ``any`` / ``not`` block) as one AST."""
    if isinstance(cond, str):
        try:
            return parse(cond)
        except ExpressionError as exc:
            raise ExpressionError(f"{where}: {exc.message}", exc.text, exc.pos) from None
    if isinstance(cond, bool | int | float):
        return parse(str(cond).lower())
    if not isinstance(cond, dict) or len(cond) != 1:
        raise ValueError(f"{where}: a condition is a string or one of all:/any:/not:")
    ((key, value),) = cond.items()
    key = str(key).lower()
    if key == "not":
        return Unary(0, "not", parse_condition(value, f"{where}.not"))
    if key not in ("all", "any"):
        raise ValueError(f"{where}: unknown block {key!r} (use all, any or not)")
    if not isinstance(value, list) or not value:
        raise ValueError(f"{where}.{key}: needs a non-empty list")
    nodes = [parse_condition(v, f"{where}.{key}[{i}]") for i, v in enumerate(value)]
    op = "and" if key == "all" else "or"
    out = nodes[0]
    for nd in nodes[1:]:
        out = Binary(0, op, out, nd)
    return out


def condition_text(cond: Condition | None) -> str:
    if cond is None:
        return ""
    if isinstance(cond, str):
        return cond
    ((key, value),) = cond.items()
    if key == "not":
        return f"not ({condition_text(value)})"
    joiner = " and " if key == "all" else " or "
    return joiner.join(f"({condition_text(v)})" for v in value)


# --------------------------------------------------------------------------- strategy

COLUMNS = {
    "entry_long": "_rule_entry_long",
    "entry_short": "_rule_entry_short",
    "exit_long": "_rule_exit_long",
    "exit_short": "_rule_exit_short",
}


class RuleStrategy(Strategy[Params]):
    """Base of strategies built from YAML rule files (one subclass per file)."""

    spec: ClassVar[RuleSpec]
    conditions: ClassVar[dict[str, Node]] = {}
    texts: ClassVar[dict[str, str]] = {}
    source_path: ClassVar[Path | None] = None
    kind: ClassVar[str] = "rules"

    def primary_timeframe(self) -> Timeframe | None:
        return self.spec.timeframe

    def analysis(self, primary: Timeframe | None = None) -> Analysis:
        primary = primary or self.spec.timeframe
        out = Analysis()
        for key, node in self.conditions.items():
            ev = Evaluator(
                None,
                self.params.model_dump(),
                pattern_params=self.spec.patterns,
                text=self.texts.get(key, ""),
            )
            ev.analyze(node, primary, out)
        return out

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        used = set(self.spec.confirm_timeframes) | self.analysis().timeframes
        primary = self.spec.timeframe
        return tuple(sorted((t for t in used if t is not primary), key=lambda t: t.rank))

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        return ()  # the expression evaluator computes (and caches) its own indicators

    def declared_indicators(self) -> tuple[IndicatorRequirement, ...]:
        """Indicators referenced by the rules (for ``strategy show``)."""
        return tuple(self.analysis().indicators.values())

    def required_patterns(self) -> tuple[PatternRequirement, ...]:
        uses_levels = (self.spec.exit.stop_loss and self.spec.exit.stop_loss.pattern) or (
            self.spec.exit.target and self.spec.exit.target.pattern
        )
        if not uses_levels:
            return ()
        primary = self.spec.timeframe
        return tuple(
            PatternRequirement(r.name, r.params, None if r.timeframe is primary else r.timeframe)
            for r in self.analysis().patterns.values()
        )

    def warmup_bars(self) -> int:
        return self.spec.warmup_bars

    def exits(self) -> tuple[ExitRule, ...]:
        x = self.spec.exit
        rules: list[ExitRule] = []
        if x.stop_loss and not x.stop_loss.pattern:
            s = x.stop_loss
            rules.append(
                AtrStop(s.atr, s.atr_length) if s.atr else FixedStop(pct=s.pct, points=s.points)
            )
        if x.target and not x.target.pattern:
            t = x.target
            if t.rr:
                rules.append(RiskRewardTarget(t.rr))
            elif t.atr:
                rules.append(AtrTarget(t.atr, t.atr_length))
            else:
                rules.append(FixedTarget(pct=t.pct, points=t.points))
        if x.trailing_stop:
            tr = x.trailing_stop
            rules.append(
                TrailingStop(
                    pct=tr.pct,
                    points=tr.points,
                    atr=tr.atr,
                    length=tr.atr_length,
                    activate_pct=tr.activate_pct,
                )
            )
        if x.time_exit_bars:
            rules.append(TimeExit(x.time_exit_bars))
        for key, side in (("exit_long", Side.LONG), ("exit_short", Side.SHORT)):
            if key in self.conditions:
                rules.append(IndicatorExit(_column_exit(COLUMNS[key], side), self.texts[key]))
        if x.end_of_day:
            rules.append(EndOfDayExit(x.end_of_day_time()))
        return tuple(rules)

    def prepare_frames(self, frames: FrameSet) -> pd.DataFrame:
        out = frames.primary.copy()
        ev = Evaluator(frames, self.params.model_dump(), pattern_params=self.spec.patterns)
        for key, node in self.conditions.items():
            ev.text = self.texts.get(key, "")
            try:
                out[COLUMNS[key]] = ev.condition(node, frames.primary_timeframe).to_numpy()
            except ExpressionError as exc:
                raise ExpressionError(f"{key}: {exc.message}", exc.text, exc.pos) from None
        return out

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        bar = ctx.bar
        for key, side in (("entry_long", Side.LONG), ("entry_short", Side.SHORT)):
            col = COLUMNS[key]
            if key not in self.conditions or not bool(bar.value(col)):
                continue
            if ctx.open_position is not None and ctx.open_position.side is side:
                continue
            stop, target = self._pattern_levels(ctx, side)
            make = ctx.enter_long if side is Side.LONG else ctx.enter_short
            return [make(self.texts[key][:120], stop_loss=stop, target=target)]
        return []

    def _pattern_levels(
        self, ctx: StrategyContext, side: Side
    ) -> tuple[float | None, float | None]:
        x = self.spec.exit
        want_stop = bool(x.stop_loss and x.stop_loss.pattern)
        want_target = bool(x.target and x.target.pattern)
        if not (want_stop or want_target):
            return None, None
        ev = ctx.last_pattern(direction=side, within=0) or ctx.last_pattern(direction=side)
        if ev is None:
            return None, None
        return (ev.invalidation if want_stop else None), (ev.target if want_target else None)


def _column_exit(column: str, side: Side) -> Any:
    def when(ctx: StrategyContext, pos: Any) -> bool:
        return bool(pos.side is side and ctx.bar.value(column))

    return when


# --------------------------------------------------------------------------- building


def _params_model(name: str, specs: Mapping[str, ParamSpec | bool | int | float | str]) -> type:
    fields: dict[str, Any] = {}
    for key, raw in specs.items():
        if not re.match(r"^[a-z_][a-z0-9_]*$", key):
            raise ValueError(f"param {key!r} must be snake_case")
        p = raw if isinstance(raw, ParamSpec) else ParamSpec(default=raw)
        typ: type = type(p.default)
        if typ is int and any(not float(v).is_integer() for v in (p.min, p.max, p.step) if v):
            typ = float
        fields[key] = (
            typ,
            param(
                p.default,
                ge=p.min,
                le=p.max,
                step=p.step,
                choices=p.choices,
                description=p.description,
            ),
        )
    return create_model(f"{_camel(name)}Params", __base__=Params, **fields)


def _camel(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("_")) or "Rule"


def build_rule_strategy(raw: Mapping[str, Any], path: Path | None = None) -> type[RuleStrategy]:
    """A :class:`RuleStrategy` subclass from a parsed YAML mapping. Raises ``ValueError`` (or
    :class:`ExpressionError`) with the reason."""
    data = dict(raw)
    if path is not None:
        data.setdefault("name", path.stem)
    try:
        spec = RuleSpec.model_validate(data)
    except ValidationError as exc:
        msgs = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'file'}: {e['msg']}" for e in exc.errors()
        )
        raise ValueError(msgs) from None
    params_model = _params_model(spec.name, spec.params)
    conditions: dict[str, Node] = {}
    texts: dict[str, str] = {}
    for key in COLUMNS:
        cond = getattr(spec, key)
        if cond is not None:
            conditions[key] = parse_condition(cond, key)
            texts[key] = condition_text(cond)
    doc = spec.description or f"Rule strategy from {path.name if path else spec.name}"
    cls = type(
        _camel(spec.name),
        (RuleStrategy,),
        {
            "__doc__": doc,
            "__module__": "backtestlab.rules",
            "spec": spec,
            "conditions": conditions,
            "texts": texts,
            "params_model": params_model,
            "version": spec.version,
            "default_execution": spec.execution,
            "source_path": path,
        },
    )
    cls.__qualname__ = f"{cls.__name__}<{path or spec.name}>"
    strategy = cls()
    for key, node in conditions.items():  # validate names / indicator params now
        ev = Evaluator(
            None, strategy.params.model_dump(), pattern_params=spec.patterns, text=texts[key]
        )
        try:
            ev.analyze(node, spec.timeframe)
        except ExpressionError as exc:
            raise ExpressionError(f"{key}: {exc.message}", exc.text, exc.pos) from None
    from backtestlab.sdk.execution import ExecutionSpec

    try:
        ExecutionSpec.parse(spec.execution)
    except ValidationError as exc:
        msgs = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        raise ValueError(f"execution: {msgs}") from None
    return cls


def read_rule_file(path: Path) -> type[RuleStrategy]:
    try:
        raw = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: not valid YAML: {exc}") from None
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: a rule strategy file must be a YAML mapping")
    try:
        return build_rule_strategy(raw, path)
    except ExpressionError as exc:
        raise ExpressionError(f"{path.name}: {exc.message}", exc.text, exc.pos) from None
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from None


def load_rule_file(path: Path) -> None:
    """Registry file loader: register the strategy defined in ``path``."""
    cls = read_rule_file(path)
    registry.strategies.add_from_file(cls.spec.name, cls, path)


__all__ = [
    "ExitSpec",
    "RuleSpec",
    "RuleStrategy",
    "build_rule_strategy",
    "load_rule_file",
    "parse_condition",
    "read_rule_file",
]
