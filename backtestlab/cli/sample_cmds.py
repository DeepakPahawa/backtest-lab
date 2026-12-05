"""``backtestlab sample ...``: generated demo data and demo backtests (no Kite needed)."""

from __future__ import annotations

from typing import Annotated

import typer

from backtestlab.cli.common import handle_errors
from backtestlab.cli.data_cmds import _ctx

sample_app = typer.Typer(
    help="Synthetic demo data and backtests, usable without a Kite login.", no_args_is_help=True
)


@sample_app.command("load")
@handle_errors
def load(
    universe: Annotated[str, typer.Option(help="Symbol list to generate data for.")] = "NIFTY50",
    demo: Annotated[
        bool, typer.Option("--demo/--no-demo", help="Also run the sample strategies once.")
    ] = True,
    if_empty: Annotated[
        bool, typer.Option("--if-empty", help="Do nothing when any candles are stored.")
    ] = False,
) -> None:
    """Write synthetic NIFTY 50 bars (1H + 1D, 2022-2024) and, with --demo, run sample strategies.

    This is NOT market data. It exists so the dashboard, API and CLI have something to show
    on a fresh install; fetching a symbol from Kite replaces its sample series.
    """
    from backtestlab.data.universe import load_universe
    from backtestlab.sample import DEMO_STRATEGIES, load_sample

    ctx = _ctx()
    if if_empty and ctx.store.list_series():
        typer.echo("Candles already stored: nothing to do.")
        return
    symbols = load_universe(universe, ctx.settings.data_dir)
    report = load_sample(ctx.store, symbols)
    typer.echo(
        f"Sample data: {report.loaded} symbols, {report.bars_1h} 1H bars, {report.bars_1d} 1D "
        f"bars (synthetic)."
    )
    if report.skipped_real:
        typer.echo(f"Kept real data for: {', '.join(report.skipped_real)}")
    if not demo:
        return
    from backtestlab.services.backtests import BacktestRequest, run_backtests
    from backtestlab.services.universes import UniverseSelector

    for name in DEMO_STRATEGIES:
        req = BacktestRequest(
            strategy=name,
            universe=UniverseSelector(symbols=symbols),
            timeframes=["1D"],
            label="sample data (synthetic)",
            fast=True,
        )
        out = run_backtests(req)
        run = out["runs"][0]
        typer.echo(f"  {name}: run {run['run_id']}, {run['trades']} trades")


@sample_app.command("clear")
@handle_errors
def clear() -> None:
    """Remove all sample series (real data is untouched; saved results stay)."""
    from backtestlab.sample import clear_sample

    typer.echo(f"Removed {clear_sample(_ctx().store)} sample series.")
