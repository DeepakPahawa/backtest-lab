"""``backtestlab backtest ...``: the full engine (costs, slippage, sizing, F&O, portfolios)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import _ctx, _exchange, _timeframe
from backtestlab.cli.strategy_cmds import _day, _instance, _sets
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.execution import ExecutionSpec

backtest_app = typer.Typer(
    help="Backtest with the full broker simulation (costs, slippage, sizing, F&O, portfolios).",
    no_args_is_help=True,
)


def _spec(base: Any, overrides: dict[str, Any]) -> ExecutionSpec:
    spec = ExecutionSpec.parse(base)
    over = {k: v for k, v in overrides.items() if v is not None}
    if "type" in over and over["type"] != spec.type:
        spec = ExecutionSpec()
    return ExecutionSpec.model_validate(spec.model_dump() | over) if over else spec


@backtest_app.command("run")
@handle_errors
def run(  # noqa: PLR0912, PLR0915
    name: Annotated[str | None, typer.Argument(help="Strategy name.")] = None,
    symbols: Annotated[list[str] | None, typer.Argument(help="Signal series symbol(s).")] = None,
    universe: Annotated[
        str | None, typer.Option("--universe", "-u", help="Universe name, e.g. NIFTYIT.")
    ] = None,
    tf: Annotated[str | None, typer.Option("--tf", help="Timeframe (default 1D).")] = None,
    start: Annotated[str | None, typer.Option("--from", help="Start trading YYYY-MM-DD.")] = None,
    end: Annotated[str | None, typer.Option("--to", help="Last bar YYYY-MM-DD.")] = None,
    exchange: Annotated[str | None, typer.Option("--exchange", "-x")] = None,
    sets: Annotated[
        list[str] | None, typer.Option("--set", help="Strategy param KEY=VALUE.")
    ] = None,
    execute: Annotated[str | None, typer.Option(help="same | future | option.")] = None,
    strike: Annotated[str | None, typer.Option(help="Option strike: ATM, ATM+1, ATM-2.")] = None,
    expiry: Annotated[str | None, typer.Option(help="Option expiry: weekly | monthly.")] = None,
    which: Annotated[str | None, typer.Option(help="Future: near | next | far.")] = None,
    option_side: Annotated[str | None, typer.Option(help="buy | sell options.")] = None,
    lots: Annotated[int | None, typer.Option(help="Lots per derivative trade.")] = None,
    capital: Annotated[
        float | None, typer.Option(help="Initial capital (per symbol if isolated).")
    ] = None,
    mode: Annotated[str | None, typer.Option(help="isolated | portfolio.")] = None,
    max_positions: Annotated[
        int | None, typer.Option(help="Portfolio: max open positions.")
    ] = None,
    cap_pct: Annotated[float | None, typer.Option(help="Max % of equity per position.")] = None,
    rank_by: Annotated[
        str | None, typer.Option(help="Rank competing entries: strength | column.")
    ] = None,
    fill: Annotated[str | None, typer.Option(help="Fill model: next_open | same_close.")] = None,
    intrabar: Annotated[
        str | None, typer.Option(help="stop_first | target_first | nearest_open.")
    ] = None,
    costs: Annotated[str | None, typer.Option(help="Cost model: zerodha | none.")] = None,
    charges_file: Annotated[Path | None, typer.Option(help="Zerodha rates YAML.")] = None,
    slippage: Annotated[
        str | None, typer.Option(help="none | ticks | pct | atr | fixed_bps.")
    ] = None,
    slip: Annotated[list[str] | None, typer.Option(help="Slippage param KEY=VALUE.")] = None,
    sizer: Annotated[
        str | None, typer.Option(help="fixed_qty | fixed_capital | pct_equity | fixed_risk | lots.")
    ] = None,
    size: Annotated[list[str] | None, typer.Option(help="Sizer param KEY=VALUE.")] = None,
    shorts: Annotated[
        str | None, typer.Option(help="Equity shorts: intraday | overnight | never.")
    ] = None,
    product: Annotated[
        str | None, typer.Option(help="Equity product: auto | delivery | intraday.")
    ] = None,
    workers: Annotated[int | None, typer.Option(help="Parallel processes (isolated mode).")] = None,
    fast: Annotated[bool, typer.Option("--fast", help="Vectorised path when supported.")] = False,
    config: Annotated[Path | None, typer.Option("--config", "-c", help="Run config YAML.")] = None,
    show_trades: Annotated[int, typer.Option("--trades", help="Trades to print.")] = 20,
    explain: Annotated[int, typer.Option(help="Reconcile N sampled trades line by line.")] = 0,
    seed: Annotated[int, typer.Option(help="Seed for --explain sampling.")] = 0,
    csv: Annotated[
        Path | None, typer.Option(help="Write every trade (with charges) to CSV.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    save: Annotated[
        bool, typer.Option("--save/--no-save", help="Store the run in the results database.")
    ] = True,
    label: Annotated[str, typer.Option(help="Free-text label stored with the run.")] = "",
    outcome: Annotated[
        str | None,
        typer.Option(help="Outcome rule: net_pnl | exit_reason | r_multiple | return_within."),
    ] = None,
    outcome_set: Annotated[
        list[str] | None, typer.Option("--outcome-set", help="Outcome param KEY=VALUE.")
    ] = None,
    benchmark: Annotated[
        str | None, typer.Option(help="Benchmark index (default: sectoral index or NIFTY 50).")
    ] = None,
) -> None:
    """Backtest a strategy on stored bars with Zerodha charges.

    Example: ``backtestlab backtest run rsi_mean_reversion TCS --from 2020-01-01 --explain 3``.
    """
    from backtestlab.data.sector_map import SectorMap
    from backtestlab.data.universe import load_universe
    from backtestlab.engine.backtester import Backtester, EngineConfig
    from backtestlab.engine.mtf import TimeframePlan
    from backtestlab.engine.reconcile import explain_trade, sample_trades

    cfg: dict[str, Any] = {}
    if config is not None:
        loaded = yaml.safe_load(config.read_text()) or {}
        if not isinstance(loaded, dict):
            fail(f"{config} must be a YAML mapping")
        cfg = loaded
    name = name or cfg.get("strategy")
    if not name:
        fail("Give a strategy name (or --config with `strategy:`)")
    c = _ctx()
    syms = list(symbols or cfg.get("symbols") or [])
    uni = universe or cfg.get("universe")
    if uni and not syms:
        syms = load_universe(uni, c.settings.data_dir, SectorMap(c.db))
    if not syms:
        fail("Give symbol(s), --universe NAME, or `symbols:` in --config")
    strategy = _instance(name, {**(cfg.get("params") or {}), **_sets(sets)})
    spec = _spec(
        cfg.get("execution", strategy.default_execution),
        {
            "type": execute,
            "strike": strike,
            "expiry": expiry,
            "which": which,
            "option_side": option_side,
            "lots": lots,
        },
    )
    engine: dict[str, Any] = dict(cfg.get("engine") or {})
    cli = {
        "initial_capital": capital or cfg.get("capital"),
        "mode": mode,
        "max_positions": max_positions,
        "per_symbol_cap_pct": cap_pct,
        "rank_by": rank_by,
        "fill_model": fill,
        "intrabar": intrabar,
        "cost_model": costs,
        "slippage_model": slippage,
        "sizer": sizer,
        "equity_shorts": shorts,
        "equity_product": product,
        "workers": workers,
        "outcome_classifier": outcome,
    }
    engine |= {k: v for k, v in cli.items() if v is not None}
    if slip:
        engine["slippage_params"] = {**engine.get("slippage_params", {}), **_sets(slip)}
    if outcome_set:
        engine["outcome_params"] = {**engine.get("outcome_params", {}), **_sets(outcome_set)}
    if size:
        engine["sizer_params"] = {**engine.get("sizer_params", {}), **_sets(size)}
    override = c.settings.data_dir / "zerodha_charges.yaml"
    chosen = charges_file or (override if override.exists() else None)
    if chosen is not None and engine.get("cost_model", "zerodha") == "zerodha":
        engine["cost_params"] = {**engine.get("cost_params", {}), "charges_file": str(chosen)}
    try:
        ecfg = EngineConfig.model_validate(engine)
    except ValidationError as exc:
        fail(
            "Invalid engine settings: "
            + "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        )

    plan = TimeframePlan.for_strategy(strategy, _timeframe(str(tf or cfg.get("timeframe") or "1D")))
    begin = _day(start or cfg.get("start"), "--from")
    finish = _day(end or cfg.get("end"), "--to")
    exch = _exchange(exchange or cfg.get("exchange") or "NSE")
    resolver = None
    if spec.type != "same":
        from backtestlab.sdk.execution import MasterResolver

        resolver = MasterResolver(c.master, c.calendar)

    def bars_for(inst: Any, timeframe: Timeframe) -> Any:
        if c.store.series_info(inst.key, timeframe.base) is None:
            return None
        return c.loader.load(inst, timeframe, None, finish)

    data = []
    for sym in syms:
        key = f"{exch.value}:{sym.upper()}"
        frames = {}
        for tfx in plan.all:
            info = c.store.series_info(key, tfx.base)
            if info is None:
                fail(
                    f"No stored {tfx.base.value} data for {key}; fetch it with "
                    f"`backtestlab data fetch --symbols {sym.upper()} --interval {tfx.base.value}`"
                )
            frames[tfx] = c.loader.load(info.instrument, tfx, None, finish)
        info = c.store.series_info(key, plan.primary.base)
        assert info is not None
        data.append((info.instrument, frames))
    recorder = None
    if save:
        from backtestlab.cli.results_cmds import RunRecorder

        recorder = RunRecorder.begin(
            c,
            strategy,
            ecfg,
            spec,
            plan,
            data,
            universe=uni,
            start=begin,
            end=finish,
            label=label,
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
            fast=fast,
        )
    except Exception as exc:
        if recorder is not None:
            recorder.fail(exc)
        raise
    run_id = recorder.finish(result, benchmark) if recorder is not None else None
    if csv is not None:
        result.trades_frame().to_csv(csv, index=False)
    instruments = {inst.key: inst for inst, _ in data}
    from backtestlab.core import registry

    cost_model = registry.cost_models.create(ecfg.cost_model, ecfg.cost_params)
    sampled = sample_trades(result.trades, explain, seed) if explain else []
    if as_json:
        out = {
            "summary": result.summary(),
            "trades": [t.model_dump(mode="json") for t in result.trades],
            "notes": result.notes,
            "explained": [
                explain_trade(t, instruments.get(t.instrument), cost_model) for t in sampled
            ],
            "run_id": run_id,
        }
        typer.echo(json.dumps(out, indent=2, default=str))
        return
    _print(result, show_trades)
    for t in sampled:
        typer.echo("")
        for line in explain_trade(t, instruments.get(t.instrument), cost_model):
            typer.echo(line)
    if csv is not None:
        typer.echo(f"\nTrades written to {csv}")
    if run_id is not None:
        typer.secho(
            f"\nSaved run {run_id}  (backtestlab results show {run_id})", fg=typer.colors.GREEN
        )


def _print(r: Any, show_trades: int) -> None:
    s = r.summary()
    typer.secho(
        f"{s['strategy']} on {', '.join(r.symbols[:5])}{' ...' if len(r.symbols) > 5 else ''} "
        f"{s['timeframe']}  ({s['mode']}, {s['execution']})",
        bold=True,
    )
    typer.echo(f"  {s['engine']}{'  [fast path]' if r.fast_path else ''}")
    typer.echo(
        f"  bars {s['bars']}  trades {s['trades']}  win {s['win_rate_pct']}%  "
        f"gross {s['gross_pnl']:,.2f}  charges {s['charges']:,.2f}  slippage {s['slippage']:,.2f}"
        f"  net {s['net_pnl']:,.2f}"
    )
    typer.echo(
        f"  capital {s['initial_capital']:,.0f} -> {s['final_equity']:,.2f}  "
        f"return {s['return_pct']}%  max DD {s['max_drawdown_pct']}%  PF {s['profit_factor']}"
    )
    if s["exit_reasons"]:
        typer.echo("  exits: " + ", ".join(f"{k} {v}" for k, v in s["exit_reasons"].items()))
    trades = r.trades[-show_trades:] if show_trades else []
    if trades:
        fmt = "%Y-%m-%d %H:%M" if r.timeframe.is_intraday else "%Y-%m-%d"
        typer.echo(
            f"  {'#':<4}{'entry':<16} {'exit':<16} {'side':<5} {'prod':<4} {'instrument':<22} "
            f"{'qty':>6} {'entry_px':>10} {'exit_px':>10} {'costs':>9} {'net_pnl':>11}  reason"
        )
        for t in trades:
            no = t.trade_id.rsplit("-", 1)[-1]
            typer.echo(
                f"  {no:<4}{t.entry_time.strftime(fmt):<16} {t.exit_time.strftime(fmt):<16} "
                f"{t.side.value:<5} {(t.product.value if t.product else ''):<4} "
                f"{t.instrument:<22} {t.quantity:>6} {t.entry_price:>10.2f} "
                f"{t.exit_price:>10.2f} {t.costs.total:>9.2f} {t.net_pnl:>11.2f}  "
                f"{t.exit_reason.value}"
            )
        if len(r.trades) > len(trades):
            typer.echo(f"  ... {len(r.trades) - len(trades)} earlier trades (--trades N)")
    for note in r.notes[:10]:
        typer.secho(f"  note: {note}", fg=typer.colors.YELLOW)
    if len(r.notes) > 10:
        typer.secho(f"  ... {len(r.notes) - 10} more notes", fg=typer.colors.YELLOW)
