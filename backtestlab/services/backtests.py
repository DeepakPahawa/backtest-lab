"""Run backtests from a request model: the engine, costs, sizing and result recording, the
same pipeline as ``backtestlab backtest run`` minus the terminal."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backtestlab.core import registry
from backtestlab.core.enums import Segment
from backtestlab.core.interfaces import Strategy
from backtestlab.core.timeframe import Timeframe
from backtestlab.services.common import ServiceError, clean, day_start, get_ctx
from backtestlab.services.universes import UniverseSelector, resolve_symbols

Progress = Callable[[int, int, str], None]


class ExecutionIn(BaseModel):
    """How signals are traded; omitted = the strategy's default (usually the cash stock)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["same", "future", "option"] | None = None
    strike: str | None = Field(default=None, description="Options: ATM, ATM+1, ATM-2.")
    expiry: str | None = Field(default=None, description="Options: weekly | monthly.")
    which: str | None = Field(default=None, description="Futures: near | next | far.")
    option_side: str | None = Field(default=None, description="buy | sell.")
    lots: int | None = Field(default=None, ge=1)


class CostsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cost_model: str = Field(default="zerodha", description="zerodha | none | ...")
    slippage_model: str = Field(default="none", description="none | ticks | pct | atr | fixed_bps")
    slippage_params: dict[str, Any] = Field(default_factory=dict, examples=[{"bps": 5}])
    fill_model: str = "next_open"
    intrabar: Literal["stop_first", "target_first", "nearest_open"] = "stop_first"


class SizingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sizer: str | None = Field(
        default=None, description="fixed_qty | fixed_capital | pct_equity | fixed_risk | lots"
    )
    sizer_params: dict[str, Any] = Field(default_factory=dict, examples=[{"pct": 10}])
    mode: Literal["isolated", "portfolio"] = "isolated"
    max_positions: int | None = Field(default=None, ge=1)
    per_symbol_cap_pct: float | None = Field(default=None, gt=0, le=100)
    equity_shorts: Literal["intraday", "overnight", "never"] = "intraday"
    equity_product: Literal["auto", "delivery", "intraday"] = "auto"


class OutcomeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classifier: str = Field(default="net_pnl", description="What counts as SUCCESS / FAILURE.")
    params: dict[str, Any] = Field(default_factory=dict)


class BacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: str = Field(examples=["rsi_mean_reversion"])
    params: dict[str, Any] = Field(default_factory=dict, description="Strategy param overrides.")
    universe: UniverseSelector
    timeframes: list[str] = Field(default_factory=lambda: ["1D"], examples=[["4H"]])
    start: date | None = None
    end: date | None = None
    capital: float = Field(default=1_000_000.0, gt=0)
    execution: ExecutionIn = Field(default_factory=ExecutionIn)
    costs: CostsIn = Field(default_factory=CostsIn)
    sizing: SizingIn = Field(default_factory=SizingIn)
    outcome: OutcomeIn = Field(default_factory=OutcomeIn)
    fast: bool = Field(default=False, description="Vectorised path when the strategy supports it.")
    workers: int = Field(default=1, ge=1, le=16)
    benchmark: str | None = None
    label: str = ""


def make_strategy(name: str, params: dict[str, Any]) -> Strategy[Any]:
    try:
        return registry.strategies.create(name, params)
    except registry.UnknownPluginError as exc:
        raise ServiceError(str(exc), 404) from exc
    except ValidationError as exc:
        msgs = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'params'}: {e['msg']}" for e in exc.errors()
        )
        raise ServiceError(f"Invalid {name} params: {msgs}", 422) from exc


def parse_timeframes(texts: list[str]) -> list[Timeframe]:
    if not texts:
        raise ServiceError("Give at least one timeframe")
    try:
        return list(dict.fromkeys(Timeframe.parse(t) for t in texts))
    except ValueError as exc:
        raise ServiceError(str(exc), 422) from exc


def _execution(req: BacktestRequest, strategy: Strategy[Any]) -> Any:
    from backtestlab.sdk.execution import ExecutionSpec

    spec = ExecutionSpec.parse(strategy.default_execution)
    over = {k: v for k, v in req.execution.model_dump().items() if v is not None}
    if "type" not in over and req.universe.derivative:
        over["type"] = "future" if req.universe.segment is Segment.FUTURES else "option"
    if "type" in over and over["type"] != spec.type:
        spec = ExecutionSpec()
    try:
        return ExecutionSpec.model_validate(spec.model_dump() | over) if over else spec
    except ValidationError as exc:
        raise ServiceError(f"Invalid execution settings: {exc.errors()[0]['msg']}", 422) from exc


def _engine_config(req: BacktestRequest, ctx: Any) -> Any:
    from backtestlab.engine.backtester import EngineConfig

    s, c, o = req.sizing, req.costs, req.outcome
    engine: dict[str, Any] = {
        "initial_capital": req.capital,
        "mode": s.mode,
        "max_positions": s.max_positions,
        "per_symbol_cap_pct": s.per_symbol_cap_pct,
        "fill_model": c.fill_model,
        "intrabar": c.intrabar,
        "cost_model": c.cost_model,
        "slippage_model": c.slippage_model,
        "slippage_params": c.slippage_params,
        "sizer": s.sizer,
        "sizer_params": s.sizer_params,
        "equity_shorts": s.equity_shorts,
        "equity_product": s.equity_product,
        "workers": req.workers,
        "outcome_classifier": o.classifier,
        "outcome_params": o.params,
    }
    engine = {k: v for k, v in engine.items() if v is not None}
    override = ctx.settings.data_dir / "zerodha_charges.yaml"
    if override.exists() and c.cost_model == "zerodha":
        engine["cost_params"] = {"charges_file": str(override)}
    try:
        cfg = EngineConfig.model_validate(engine)
    except ValidationError as exc:
        raise ServiceError(
            "Invalid engine settings: "
            + "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()),
            422,
        ) from exc
    for kind, reg, name in (
        ("cost model", registry.cost_models, cfg.cost_model),
        ("slippage model", registry.slippage_models, cfg.slippage_model),
        ("fill model", registry.fill_models, cfg.fill_model),
        ("outcome classifier", registry.outcome_classifiers, cfg.outcome_classifier),
        ("sizer", registry.sizers, cfg.sizer),
    ):
        if name is not None and name not in reg.names():
            raise ServiceError(f"Unknown {kind} {name!r}. Available: {', '.join(reg.names())}", 422)
    return cfg


def validate(req: BacktestRequest) -> list[str]:
    """Check everything that needs no market data; returns the resolved symbols."""
    ctx = get_ctx()
    make_strategy(req.strategy, req.params)
    parse_timeframes(req.timeframes)
    _engine_config(req, ctx)
    if req.start and req.end and req.start >= req.end:
        raise ServiceError("start must be before end", 422)
    symbols = resolve_symbols(ctx, req.universe)
    if not symbols:
        raise ServiceError("The selected universe has no symbols", 422)
    return symbols


def run_backtests(req: BacktestRequest, progress: Progress | None = None) -> dict[str, Any]:
    """Run ``req`` once per timeframe; every run is saved to the results database."""
    from backtestlab.engine.mtf import TimeframePlan

    ctx = get_ctx()
    strategy = make_strategy(req.strategy, req.params)
    timeframes = parse_timeframes(req.timeframes)
    ecfg = _engine_config(req, ctx)
    spec = _execution(req, strategy)
    symbols = resolve_symbols(ctx, req.universe)
    if not symbols:
        raise ServiceError("The selected universe has no symbols", 422)
    begin, finish = day_start(req.start), day_start(req.end)
    exch = req.universe.exchange
    runs: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen: set[Timeframe] = set()
    for n, tf in enumerate(timeframes, start=1):
        plan = TimeframePlan.for_strategy(strategy, tf)
        if plan.primary in seen:
            continue  # the strategy fixes its own timeframe: one run is enough
        seen.add(plan.primary)
        if progress:
            progress(n - 1, len(timeframes), f"backtesting {plan.primary.value}")
        try:
            runs.append(
                _run_one(ctx, req, strategy, plan, spec, ecfg, symbols, exch, begin, finish)
                | {"timeframe": plan.primary.value}
            )
        except ServiceError as exc:
            errors.append({"timeframe": plan.primary.value, "error": str(exc)})
        except Exception as exc:  # one bad timeframe must not hide the others
            msg = f"{type(exc).__name__}: {exc}"
            errors.append({"timeframe": plan.primary.value, "error": msg})
    if progress:
        progress(len(timeframes), len(timeframes), "done")
    if not runs:
        raise ServiceError("; ".join(f"{e['timeframe']}: {e['error']}" for e in errors) or "no run")
    return clean({"runs": runs, "errors": errors, "symbols": symbols})


def _load_data(
    ctx: Any, plan: Any, symbols: list[str], exch: Any, finish: Any
) -> tuple[list[tuple[Any, dict[Timeframe, Any]]], list[str]]:
    data: list[tuple[Any, dict[Timeframe, Any]]] = []
    skipped: list[str] = []
    for sym in symbols:
        key = f"{exch.value}:{sym.upper()}"
        frames: dict[Timeframe, Any] = {}
        for t in plan.all:
            info = ctx.store.series_info(key, t.base)
            if info is None:
                break
            frame = ctx.loader.load(info.instrument, t, None, finish)
            if frame is None or len(frame) == 0:
                break
            frames[t] = frame
        else:
            info = ctx.store.series_info(key, plan.primary.base)
            data.append((info.instrument, frames))
            continue
        skipped.append(sym)
    return data, skipped


def _run_one(  # noqa: PLR0917
    ctx: Any,
    req: BacktestRequest,
    strategy: Strategy[Any],
    plan: Any,
    spec: Any,
    ecfg: Any,
    symbols: list[str],
    exch: Any,
    begin: Any,
    finish: Any,
) -> dict[str, Any]:
    from backtestlab.cli.results_cmds import RunRecorder
    from backtestlab.engine.backtester import Backtester

    data, skipped = _load_data(ctx, plan, symbols, exch, finish)
    if not data:
        need = ", ".join(sorted({t.base.value for t in plan.all}))
        raise ServiceError(
            f"No stored {need} data for any of the {len(symbols)} selected symbols. "
            "Fetch it on the Data page first.",
            409,
        )
    resolver = None
    if spec.type != "same":
        from backtestlab.sdk.execution import MasterResolver

        resolver = MasterResolver(ctx.master, ctx.calendar)

    def bars_for(inst: Any, timeframe: Timeframe) -> Any:
        if ctx.store.series_info(inst.key, timeframe.base) is None:
            return None
        return ctx.loader.load(inst, timeframe, None, finish)

    uni_name = req.universe.name or ", ".join(
        [*req.universe.industries, *req.universe.indices, *req.universe.sectors]
    )
    recorder = RunRecorder.begin(
        ctx,
        strategy,
        ecfg,
        spec,
        plan,
        data,
        universe=uni_name or None,
        start=begin,
        end=finish,
        label=req.label,
    )
    try:
        result = Backtester(ecfg).run(
            strategy,
            data,
            timeframe=plan.primary,
            execution=spec,
            resolver=resolver,
            bars_for=bars_for if spec.type != "same" else None,
            start=begin,
            fast=req.fast,
        )
        if skipped:
            result.notes.append(
                f"{len(skipped)} symbol(s) skipped, no stored {plan.primary.base.value} data: "
                + ", ".join(skipped[:20])
                + (" ..." if len(skipped) > 20 else "")
            )
    except Exception as exc:
        recorder.fail(exc)
        raise
    run_id = recorder.finish(result, req.benchmark)
    overall = recorder.store.overall(run_id)
    return {
        "run_id": run_id,
        "symbols": len(data),
        "skipped": skipped,
        "trades": int(overall.get("trades") or 0),
        "success_rate": overall.get("success_rate"),
        "net_pnl": overall.get("net_pnl"),
        "profit_factor": overall.get("profit_factor"),
        "max_drawdown_pct": overall.get("max_drawdown_pct"),
    }
