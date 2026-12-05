"""``backtestlab live ...``: live / paper trading of the ETF strategy (docs/live-trading.md)."""

from __future__ import annotations

import json
from typing import Annotated, Any

import typer

from backtestlab.cli.common import fail, handle_errors

live_app = typer.Typer(
    help="Live / paper trading: status, dry runs, kill switch, arming, watchlist.",
    no_args_is_help=True,
)


def _svc() -> Any:
    from backtestlab.services import live

    return live


def _run(fn: Any, *args: Any, **kwargs: Any) -> Any:
    from backtestlab.services.common import ServiceError

    try:
        return fn(*args, **kwargs)
    except ServiceError as exc:
        fail(str(exc), code=2 if exc.status == 409 else 1)


def _echo(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))


@live_app.command()
@handle_errors
def status() -> None:
    """Mode, switches, watchlist, Kite session and today's signals."""
    st = _run(_svc().live_status)
    typer.echo(
        f"mode={st['mode']} enabled={st['enabled']} armed={st['armed']} "
        f"kill_switch={st['kill_switch']} kite={st['kite']['status']}"
    )
    typer.echo(
        f"strategy={st['strategy']} target=+{st['target_pct']}% "
        f"alloc<={st['max_alloc_pct']}% check at {st['eval_time']} IST"
    )
    typer.echo(f"watchlist: {', '.join(st['watchlist'])}")
    typer.echo(f"open positions: {st['open_positions']}")
    if "paper_cash" in st:
        typer.echo(f"paper cash: {st['paper_cash']:,.2f}")
    for sig in st["today_signals"]:
        typer.echo(f"  {sig['symbol']:<12} {sig['decision']:<10} {sig['reason']}")


@live_app.command()
@handle_errors
def run(
    dry_run: Annotated[
        bool, typer.Option("--dry-run/--execute", help="Dry run (default) or place orders.")
    ] = True,
) -> None:
    """Run today's check now. A dry run evaluates and sizes everything but places nothing."""
    svc = _svc()
    confirm = None
    if not dry_run:
        mode = svc.build_engine().mode
        if mode == "live":
            confirm = typer.prompt('This places REAL orders. Type "LIVE" to continue')
    out = _run(svc.run_now, dry_run=dry_run, confirm=confirm)
    typer.echo(
        f"{out.get('date', '')} mode={out.get('mode')} dry_run={out.get('dry_run')} "
        f"cash={out.get('cash_at_start')}"
    )
    for r in out.get("results", []):
        extra = f" qty={r['qty']} @ {r['price']}" if r.get("qty") is not None else ""
        typer.echo(f"  {r['symbol']:<12} {r['decision']:<10}{extra} {r.get('reason', '')}")
    if out.get("status") != "ok":
        typer.echo(out.get("message", ""))


@live_app.command()
@handle_errors
def reconcile() -> None:
    """Sync order fills and GTT targets now."""
    _echo(_run(_svc().reconcile))


@live_app.command()
@handle_errors
def kill(
    off: Annotated[bool, typer.Option("--off", help="Turn the kill switch off.")] = False,
    reason: Annotated[str, typer.Option(help="Why (shown in notifications).")] = "",
) -> None:
    """Kill switch: no new buys while on (targets of filled buys are still placed)."""
    st = _run(_svc().set_kill_switch, not off, reason)
    typer.echo(f"kill_switch={st['kill_switch']}")


@live_app.command()
@handle_errors
def arm(
    disarm: Annotated[bool, typer.Option("--disarm", help="Disarm instead.")] = False,
) -> None:
    """Arm real-order placement (needed in LIVE__MODE=live, after LIVE__ENABLED=true)."""
    confirm = None if disarm else typer.prompt('Type "LIVE" to allow real orders')
    st = _run(_svc().set_armed, not disarm, confirm)
    typer.echo(f"armed={st['armed']} mode={st['mode']}")


@live_app.command()
@handle_errors
def watchlist(
    symbols: Annotated[
        list[str] | None, typer.Argument(help="New list (e.g. NIFTYBEES GOLDBEES); omit to show.")
    ] = None,
) -> None:
    """Show or replace the watched symbols."""
    svc = _svc()
    st = _run(svc.set_watchlist, symbols) if symbols else _run(svc.live_status)
    typer.echo(", ".join(st["watchlist"]))


@live_app.command()
@handle_errors
def orders(limit: Annotated[int, typer.Option(min=1)] = 20) -> None:
    """Recent buy orders."""
    for o in _run(_svc().list_orders, limit):
        typer.echo(
            f"{o['trade_date']} {o['symbol']:<12} {o['mode']:<5} {o['status']:<9} "
            f"qty={o['qty']} filled={o['filled_qty']} avg={o['avg_price']} {o['message'][:60]}"
        )


@live_app.command()
@handle_errors
def positions(limit: Annotated[int, typer.Option(min=1)] = 20) -> None:
    """Positions and their GTT targets."""
    for p in _run(_svc().list_positions, limit):
        typer.echo(
            f"{p['symbol']:<12} {p['mode']:<5} {p['status']:<8} qty={p['qty']} "
            f"entry={p['entry_price']} target={p['target_price']} gtt={p['gtt_id']}"
        )


@live_app.command("gen-key")
def gen_key() -> None:
    """Print a new random key for SESSION_ENCRYPTION_KEY, and one for API_TOKEN."""
    import secrets

    from cryptography.fernet import Fernet

    typer.echo(f"SESSION_ENCRYPTION_KEY={Fernet.generate_key().decode()}")
    typer.echo(f"API_TOKEN={secrets.token_urlsafe(32)}")
