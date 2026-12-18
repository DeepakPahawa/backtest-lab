"""``backtestlab smc ...``: explain a trade in Smart Money Concepts terms."""

from __future__ import annotations

from typing import Annotated

import pandas as pd
import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import _ctx, _exchange, _timeframe
from backtestlab.core.market import IST_NAME
from backtestlab.indicators.smc import SmcParams
from backtestlab.services.smc import explain_trade

smc_app = typer.Typer(help="Smart Money Concepts tools.", no_args_is_help=True)


@smc_app.command("explain")
@handle_errors
def explain(
    symbol: Annotated[str, typer.Argument(help="Trading symbol, e.g. RELIANCE.")],
    at: Annotated[str, typer.Option("--at", help="Entry (fill) time, e.g. '2024-03-05 09:15'.")],
    side: Annotated[str, typer.Option(help="long or short.")] = "long",
    timeframe: Annotated[str, typer.Option("--timeframe", "-t", help="1H, 4H, 1D, 1W.")] = "1D",
    exchange: Annotated[str, typer.Option("--exchange", "-x")] = "NSE",
    swing: Annotated[int, typer.Option(help="Bars each side of a swing point.")] = 3,
) -> None:
    """Which SMC ingredients (structure, sweep, order block, FVG, discount) backed this trade."""
    if side not in ("long", "short"):
        fail("--side must be long or short")
    when = pd.Timestamp(at)
    when = when.tz_localize(IST_NAME) if when.tzinfo is None else when.tz_convert(IST_NAME)

    c = _ctx()
    key = f"{_exchange(exchange).value}:{symbol.upper()}"
    tf = _timeframe(timeframe)
    info = c.store.series_info(key, tf.base)
    if info is None:
        fail(f"No stored {tf.base.value} data for {key}; fetch it with `backtestlab data fetch`")
    bars = c.loader.load(info.instrument, tf)
    result = explain_trade(bars, when, side, SmcParams(swing=swing))  # type: ignore[arg-type]

    typer.secho(
        f"{side.upper()} {key} {tf.value} as of bar {result.signal_bar:%Y-%m-%d %H:%M}", bold=True
    )
    for chk in result.checks:
        mark = (
            typer.style("PASS", fg=typer.colors.GREEN)
            if chk.passed
            else typer.style("----", fg=typer.colors.RED)
        )
        typer.echo(f"  [{mark}] {chk.name:<20} {chk.detail}")
    typer.secho(f"Score {result.score}/{len(result.checks)}: {result.verdict}", bold=True)


__all__ = ["smc_app"]
