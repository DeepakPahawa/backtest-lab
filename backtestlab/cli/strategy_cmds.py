"""``backtestlab strategy ...``: list, inspect, scaffold and run strategies."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import Ctx, _ctx, _exchange, _timeframe
from backtestlab.cli.indicator_cmds import param_rows
from backtestlab.cli.pattern_cmds import _coerce
from backtestlab.core import registry
from backtestlab.core.interfaces import Strategy
from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.execution import ExecutionSpec
from backtestlab.sdk.expr import ExpressionError

strategy_app = typer.Typer(help="List, inspect, scaffold and run strategies.", no_args_is_help=True)


def _kind(cls: type[Any]) -> str:
    return "yaml" if getattr(cls, "kind", "") == "rules" else "python"


def _instance(name: str, params: dict[str, Any] | None = None) -> Strategy[Any]:
    try:
        return registry.strategies.create(name, params)
    except ValidationError as exc:
        msgs = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'params'}: {e['msg']}" for e in exc.errors()
        )
        fail(f"Invalid {name} params: {msgs}")


def _describe(name: str) -> dict[str, Any]:
    cls = registry.strategies.get(name)
    row: dict[str, Any] = {
        "name": name,
        "kind": _kind(cls),
        "version": cls.version,
        "summary": cls.summary(),
        "file": str(registry.strategies.source_file(name) or ""),
    }
    try:
        s = cls()
        tf = s.primary_timeframe()
        row["timeframe"] = tf.value if tf else None
        row["confirm_timeframes"] = [t.value for t in s.required_timeframes()]
        row["execution"] = ExecutionSpec.parse(s.default_execution).describe()
    except Exception as exc:  # a broken strategy must not hide the others
        row["error"] = str(exc)
    return row


@strategy_app.command("list")
@handle_errors
def list_strategies(
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Every strategy: Python files and YAML rule files in strategies/ and PLUGINS_DIR."""
    try:
        rows = [_describe(n) for n in registry.strategies.names()]
    except registry.PluginLoadError as exc:
        fail(str(exc))
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    w = max((len(r["name"]) for r in rows), default=4)
    typer.secho(f"{'NAME':<{w}}  KIND    TIMEFRAMES       EXECUTION", bold=True)
    for r in rows:
        tfs = r.get("timeframe") or "any"
        if r.get("confirm_timeframes"):
            tfs += " +" + ",".join(r["confirm_timeframes"])
        execution = r.get("execution", "")
        typer.echo(f"{r['name']:<{w}}  {r['kind']:<6}  {tfs:<15}  {execution}")
        if r.get("error"):
            typer.secho(f"{'':<{w}}  error: {r['error']}", fg=typer.colors.RED)
        elif r["summary"]:
            typer.echo(f"{'':<{w}}  {r['summary']}")
    typer.echo(f"\n{len(rows)} strategies. Details: backtestlab strategy show NAME")


@strategy_app.command("show")
@handle_errors
def show(
    name: Annotated[str, typer.Argument(help="Strategy name.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """A strategy's params (defaults, optimisation ranges), timeframes, indicators, patterns,
    exits and default execution."""
    try:
        cls = registry.strategies.get(name)
    except registry.RegistryError as exc:
        fail(str(exc))
    s = cls()
    info = _describe(name)
    rows = param_rows(cls)
    space = cls.params_model.search_space()
    declared = getattr(s, "declared_indicators", s.required_indicators)()
    info |= {
        "params": [
            {
                "name": n,
                "default": d,
                "type": t,
                "description": desc,
                "search": [str(v) for v in space[n].values()] if n in space else None,
            }
            for n, d, t, desc in rows
        ],
        "indicators": [_req_text(r) for r in declared],
        "patterns": [
            p.name + (f" on {p.timeframe.value}" if p.timeframe else "")
            for p in s.required_patterns()
        ],
        "exits": [r.describe() for r in s.exits()],
    }
    texts = getattr(cls, "texts", None)
    if texts:
        info["rules"] = dict(texts)
    if as_json:
        typer.echo(json.dumps(info, indent=2, default=str))
        return
    typer.secho(f"{name}  v{info['version']}  ({info['kind']})", bold=True)
    if info["summary"]:
        typer.echo(f"  {info['summary']}")
    typer.echo(f"  file:       {info['file']}")
    tfs = info.get("timeframe") or "any (--tf)"
    typer.echo(
        f"  timeframe:  {tfs}"
        + (
            f"  confirm: {', '.join(info['confirm_timeframes'])}"
            if info.get("confirm_timeframes")
            else ""
        )
    )
    typer.echo(f"  execution:  {info.get('execution', '')}")
    for key in ("rules", "indicators", "patterns", "exits"):
        items = info.get(key)
        if not items:
            continue
        typer.echo(f"  {key}:")
        if isinstance(items, dict):
            for k, v in items.items():
                typer.echo(f"    {k}: {v}")
        else:
            for v in items:
                typer.echo(f"    {v}")
    if info["params"]:
        typer.echo("  params:")
        for p in info["params"]:
            search = f"  search: {','.join(p['search'])}" if p["search"] else ""
            desc = f"  {p['description']}" if p["description"] else ""
            typer.echo(f"    --set {p['name']}={p['default']}  ({p['type']}){desc}{search}")


def _req_text(r: Any) -> str:
    args = ", ".join(f"{k}={getattr(v, 'value', v)}" for k, v in r.params.items())
    text = f"{r.name}({args})" + (f" on {r.timeframe.value}" if r.timeframe else "")
    return text if r.column.startswith(f"{r.name}(") else f"{r.column} = {text}"


@strategy_app.command("validate")
def validate(path: Annotated[Path, typer.Argument(help="A YAML rule strategy file.")]) -> None:
    """Check a YAML rule strategy file (syntax, names, indicator params) without running it."""
    from backtestlab.sdk.rules import read_rule_file

    try:
        cls = read_rule_file(path)
    except (ExpressionError, ValueError, OSError) as exc:
        fail(str(exc))
    s = cls()
    typer.echo(f"OK: {cls.spec.name} ({path})")
    tf = s.primary_timeframe()
    typer.echo(
        f"  timeframe {tf.value if tf else 'any'}; confirm "
        f"{', '.join(t.value for t in s.required_timeframes()) or 'none'}"
    )
    for r in s.declared_indicators():
        typer.echo(f"  indicator {r.column}")


def _default_dirs(ctx: Ctx) -> tuple[Path, Path, bool]:
    """(strategies dir, tests dir, is a plugin dir)."""
    import backtestlab.strategies as pkg

    if ctx.settings.plugins_dir is not None:
        d = Path(ctx.settings.plugins_dir)
        return d, d / "tests", True
    pkg_dir = Path(pkg.__file__).resolve().parent
    cwd = Path.cwd().resolve()
    if pkg_dir.is_relative_to(cwd):
        return pkg_dir, pkg_dir.parent / "tests" / "strategies", False
    d = cwd / "strategies"
    return d, d / "tests", True


@strategy_app.command("new")
@handle_errors
def new(
    name: Annotated[str, typer.Argument(help="snake_case strategy name.")],
    rules: Annotated[
        bool, typer.Option("--rules", "--yaml", help="A YAML rule strategy (no code).")
    ] = False,
    directory: Annotated[
        Path | None,
        typer.Option(
            "--dir",
            help="Where the strategy file goes (default: backtestlab/"
            "strategies in a checkout, else PLUGINS_DIR or ./strategies).",
        ),
    ] = None,
    no_test: Annotated[bool, typer.Option("--no-test")] = False,
    no_config: Annotated[bool, typer.Option("--no-config")] = False,
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing files.")] = False,
) -> None:
    """Scaffold a strategy (Python, or YAML with --rules) + a test + a run config."""
    from backtestlab.sdk.scaffold import scaffold

    if name in registry.strategies.names() and not force:
        src = registry.strategies.source_file(name)
        fail(f"A strategy called {name!r} already exists ({src}); pick another name")
    c = _ctx()
    sdir, tdir, plugin = _default_dirs(c)
    if directory is not None:
        sdir = directory.resolve()
        import backtestlab.strategies as pkg

        plugin = sdir != Path(pkg.__file__).resolve().parent
        tdir = sdir / "tests" if plugin else tdir
    try:
        out = scaffold(
            name,
            sdir,
            None if no_test else tdir,
            None if no_config else Path.cwd() / "configs",
            rules=rules,
            plugin_dir=plugin,
            force=force,
        )
    except FileExistsError as exc:
        fail(str(exc))
    typer.echo(f"Created {out.strategy}")
    for p in (out.test, out.config):
        if p is not None:
            typer.echo(f"Created {p}")
    in_registry_path = not plugin or (
        c.settings.plugins_dir is not None and Path(c.settings.plugins_dir).resolve() == sdir
    )
    if in_registry_path:
        try:
            registry.strategies.discover(force=True)
        except registry.RegistryError as exc:
            fail(f"The new file does not load: {exc}")
        if name not in registry.strategies.names():
            fail(f"{out.strategy} was written but {name!r} did not register")
        typer.echo(f"Registered {name!r}: it now shows in `backtestlab strategy list`.")
    else:
        typer.secho(
            f"note: {sdir} is not searched by default; set PLUGINS_DIR={sdir} or pass "
            f"--plugins-dir {sdir}",
            fg=typer.colors.YELLOW,
        )
    typer.echo(f"\nRun it:  backtestlab strategy run {name} RELIANCE --tf 1D --from 2023-01-01")
    if out.config is not None:
        typer.echo(f"     or:  backtestlab strategy run --config {out.config}")


def _day(text: str | None, hint: str) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.combine(date.fromisoformat(str(text)), time(0, 0), tzinfo=IST)
    except ValueError:
        raise typer.BadParameter(f"{text!r} is not YYYY-MM-DD", param_hint=hint) from None


def _sets(items: list[str] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for raw in items or []:
        key, eq, value = raw.partition("=")
        if not eq:
            raise typer.BadParameter(f"{raw!r}; use KEY=VALUE", param_hint="--set")
        out[key.strip()] = _coerce(value.strip())
    return out


@strategy_app.command("run")
@handle_errors
def run(  # noqa: PLR0912, PLR0915
    name: Annotated[str | None, typer.Argument(help="Strategy name.")] = None,
    symbols: Annotated[list[str] | None, typer.Argument(help="Signal series symbol(s).")] = None,
    tf: Annotated[
        str | None, typer.Option("--tf", help="Timeframe if the strategy has none (1D).")
    ] = None,
    start: Annotated[str | None, typer.Option("--from", help="Start trading YYYY-MM-DD.")] = None,
    end: Annotated[str | None, typer.Option("--to", help="Last bar YYYY-MM-DD.")] = None,
    exchange: Annotated[str | None, typer.Option("--exchange", "-x")] = None,
    sets: Annotated[
        list[str] | None, typer.Option("--set", help="Param override KEY=VALUE (repeatable).")
    ] = None,
    execute: Annotated[
        str | None, typer.Option("--execute", help="same | future | option.")
    ] = None,
    strike: Annotated[str | None, typer.Option(help="Option strike: ATM, ATM+1, ATM-2.")] = None,
    expiry: Annotated[str | None, typer.Option(help="Option expiry: weekly | monthly.")] = None,
    which: Annotated[str | None, typer.Option(help="Future: near | next | far.")] = None,
    option_side: Annotated[str | None, typer.Option(help="buy | sell options.")] = None,
    lots: Annotated[int | None, typer.Option(help="Lots per derivative trade.")] = None,
    capital: Annotated[float | None, typer.Option(help="Initial capital.")] = None,
    config: Annotated[Path | None, typer.Option("--config", "-c", help="Run config YAML.")] = None,
    show_trades: Annotated[int, typer.Option("--trades", help="Trades to print.")] = 20,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Run a strategy on stored bars (next-open fills, no costs) and print its trades.

    Example: ``backtestlab strategy run rsi_ema_pullback RELIANCE --from 2023-01-01``.
    """
    from backtestlab.engine.mtf import TimeframePlan
    from backtestlab.engine.runner import run_strategy

    cfg: dict[str, Any] = {}
    if config is not None:
        loaded = yaml.safe_load(config.read_text()) or {}
        if not isinstance(loaded, dict):
            fail(f"{config} must be a YAML mapping")
        cfg = loaded
    name = name or cfg.get("strategy")
    if not name:
        fail("Give a strategy name (or --config with `strategy:`)")
    syms = list(symbols or cfg.get("symbols") or ([cfg["symbol"]] if cfg.get("symbol") else []))
    if not syms:
        fail("Give at least one symbol (or `symbols:` in --config)")
    params = {**(cfg.get("params") or {}), **_sets(sets)}
    strategy = _instance(name, params)

    raw_exec: Any = cfg.get("execution", strategy.default_execution)
    spec = ExecutionSpec.parse(raw_exec)
    overrides = {
        k: v
        for k, v in {
            "type": execute,
            "strike": strike,
            "expiry": expiry,
            "which": which,
            "option_side": option_side,
            "lots": lots,
        }.items()
        if v is not None
    }
    if execute is not None and execute != spec.type:
        spec = ExecutionSpec()
    if overrides:
        spec = ExecutionSpec.model_validate(spec.model_dump() | overrides)

    tf_text = tf or cfg.get("timeframe") or "1D"
    plan = TimeframePlan.for_strategy(strategy, _timeframe(str(tf_text)))
    begin = _day(start or cfg.get("start"), "--from")
    finish = _day(end or cfg.get("end"), "--to")
    exch = _exchange(exchange or cfg.get("exchange") or "NSE")
    money = float(capital or cfg.get("capital") or 1_000_000)

    c = _ctx()
    resolver = None
    if spec.type != "same":
        from backtestlab.sdk.execution import MasterResolver

        resolver = MasterResolver(c.master, c.calendar)

    def bars_for(inst: Any, timeframe: Timeframe) -> Any:
        if c.store.series_info(inst.key, timeframe.base) is None:
            return None
        return c.loader.load(inst, timeframe, None, finish)

    results = []
    for sym in syms:
        key = f"{exch.value}:{sym.upper()}"
        frames = {}
        for t in plan.all:
            info = c.store.series_info(key, t.base)
            if info is None:
                fail(
                    f"No stored {t.base.value} data for {key}; fetch it with "
                    f"`backtestlab data fetch --symbols {sym.upper()} --interval {t.base.value}`"
                )
            frames[t] = c.loader.load(info.instrument, t, None, finish)
        instrument = c.store.series_info(key, plan.primary.base).instrument  # type: ignore[union-attr]
        try:
            res = run_strategy(
                strategy,
                instrument,
                frames,
                timeframe=plan.primary,
                execution=spec,
                resolver=resolver,
                bars_for=bars_for,
                initial_capital=money,
                start=begin,
            )
        except ExpressionError as exc:
            fail(str(exc))
        results.append(res)

    if as_json:
        out = [
            {
                "summary": r.summary(),
                "trades": [t.model_dump(mode="json") for t in r.trades],
                "notes": r.notes,
            }
            for r in results
        ]
        typer.echo(json.dumps(out if len(out) > 1 else out[0], indent=2, default=str))
        return
    for r in results:
        _print_result(r, show_trades)


def _print_result(r: Any, show_trades: int) -> None:
    s = r.summary()
    typer.secho(
        f"{s['strategy']} on {s['instrument']} {s['timeframe']}  ({s['execution']})", bold=True
    )
    typer.echo(
        f"  bars {s['bars']}  signals {s['signals']}  trades {s['trades']}  "
        f"win {s['win_rate_pct']}%  net P&L {s['net_pnl']:,.2f}  return {s['return_pct']}%  "
        f"max DD {s['max_drawdown_pct']}%  PF {s['profit_factor']}"
    )
    if s["exit_reasons"]:
        typer.echo("  exits: " + ", ".join(f"{k} {v}" for k, v in s["exit_reasons"].items()))
    trades = r.trades[-show_trades:] if show_trades else []
    if trades:
        intraday = r.timeframe.is_intraday
        fmt = "%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"
        typer.echo(
            f"  {'entry':<16} {'exit':<16} {'side':<5} {'instrument':<24} {'qty':>6} "
            f"{'entry_px':>10} {'exit_px':>10} {'net_pnl':>11}  reason"
        )
        for t in trades:
            typer.echo(
                f"  {t.entry_time.strftime(fmt):<16} {t.exit_time.strftime(fmt):<16} "
                f"{t.side.value:<5} {t.instrument:<24} {t.quantity:>6} {t.entry_price:>10.2f} "
                f"{t.exit_price:>10.2f} {t.net_pnl:>11.2f}  {t.exit_reason.value}"
            )
        if len(r.trades) > len(trades):
            typer.echo(f"  ... {len(r.trades) - len(trades)} earlier trades (--trades N)")
    for note in r.notes[:10]:
        typer.secho(f"  note: {note}", fg=typer.colors.YELLOW)
    if len(r.notes) > 10:
        typer.secho(f"  ... {len(r.notes) - 10} more notes", fg=typer.colors.YELLOW)
    typer.echo("  (quick run: next-open fills, no costs or slippage)")
