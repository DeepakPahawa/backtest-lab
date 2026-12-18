"""``backtestlab`` command-line interface."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from backtestlab.cli.alert_cmds import alerts_app
from backtestlab.cli.backtest_cmds import backtest_app
from backtestlab.cli.data_cmds import data_app
from backtestlab.cli.experiment_cmds import experiment_app
from backtestlab.cli.indicator_cmds import indicators_app
from backtestlab.cli.kite_cmds import kite_app
from backtestlab.cli.live_cmds import live_app
from backtestlab.cli.pattern_cmds import patterns_app
from backtestlab.cli.results_cmds import results_app
from backtestlab.cli.sample_cmds import sample_app
from backtestlab.cli.schedule_cmds import schedule_app
from backtestlab.cli.serve_cmds import api_app, dashboard_app
from backtestlab.cli.smc_cmds import smc_app
from backtestlab.cli.strategy_cmds import strategy_app
from backtestlab.cli.universe_cmds import universe_app
from backtestlab.core import registry
from backtestlab.log import configure_logging
from backtestlab.settings import get_settings

app = typer.Typer(help="BacktestLab: backtesting for Indian markets.", no_args_is_help=True)
plugins_app = typer.Typer(help="Inspect registered plugins.", no_args_is_help=True)
app.add_typer(plugins_app, name="plugins")
app.add_typer(kite_app, name="kite")
app.add_typer(data_app, name="data")
app.add_typer(universe_app, name="universe")
app.add_typer(indicators_app, name="indicators")
app.add_typer(patterns_app, name="patterns")
app.add_typer(smc_app, name="smc")
app.add_typer(strategy_app, name="strategy")
app.add_typer(backtest_app, name="backtest")
app.add_typer(results_app, name="results")
app.add_typer(experiment_app, name="experiment")
app.add_typer(schedule_app, name="schedule")
app.add_typer(live_app, name="live")
app.add_typer(alerts_app, name="alerts")
app.add_typer(sample_app, name="sample")
app.add_typer(api_app, name="api")
app.add_typer(dashboard_app, name="dashboard")


@app.callback()
def main(
    plugins_dir: Annotated[
        Path | None,
        typer.Option(help="Extra plugin directory (default: PLUGINS_DIR from settings)."),
    ] = None,
) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    extra = plugins_dir or settings.plugins_dir
    if extra is not None:
        try:
            registry.add_plugin_dir(extra)
        except registry.RegistryError as exc:
            raise typer.BadParameter(str(exc), param_hint="--plugins-dir") from exc


def _registries(kind: str | None) -> list[registry.Registry[object]]:
    if kind is None:
        return list(registry.REGISTRIES.values())
    try:
        return [registry.get_registry(kind)]
    except registry.UnknownPluginError as exc:
        raise typer.BadParameter(str(exc), param_hint="--kind") from exc


@plugins_app.command("list")
def list_plugins(
    kind: Annotated[
        str | None, typer.Option("--kind", "-k", help="Only this kind, e.g. strategies.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """List every plugin kind and the plugins registered under it."""
    try:
        info = {r.kind: r.describe_all() for r in _registries(kind)}
    except registry.PluginLoadError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    if as_json:
        typer.echo(json.dumps({k: [p.to_dict() for p in v] for k, v in info.items()}, indent=2))
        return
    for k, plugins in info.items():
        typer.secho(f"{k} ({len(plugins)})", bold=True)
        if not plugins:
            typer.echo("  (none)")
        width = max((len(p.name) for p in plugins), default=0)
        for p in plugins:
            summary = f"  {p.summary}" if p.summary else ""
            typer.echo(f"  {p.name:<{width}}  v{p.version}{summary}")


@plugins_app.command("show")
def show_plugin(
    kind: Annotated[str, typer.Argument(help="Plugin kind, e.g. strategies or strategy.")],
    name: Annotated[str, typer.Argument(help="Registered plugin name.")],
) -> None:
    """Show one plugin's details and its params JSON Schema."""
    try:
        info = registry.get_registry(kind).describe(name)
    except registry.RegistryError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(info.to_dict(), indent=2))


if __name__ == "__main__":
    app()
