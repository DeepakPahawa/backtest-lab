"""``backtestlab alerts ...``: ETF Trend Plan alerts (which of your ETFs trigger today)."""

from __future__ import annotations

from typing import Annotated

import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.live.notify import TelegramNotifier
from backtestlab.settings import Settings, get_settings

alerts_app = typer.Typer(
    help="ETF Trend Plan alerts: your ETFs, today's signal, Telegram.", no_args_is_help=True
)


@alerts_app.command("select")
@handle_errors
def select(
    symbols: Annotated[list[str], typer.Argument(help="ETF symbols to watch.")],
) -> None:
    """Save the ETFs to watch (replaces the selection)."""
    from backtestlab.services.etf_trend_alerts import set_selection

    chosen = set_selection(symbols)
    typer.echo(f"Watching {len(chosen)} ETFs: {' '.join(chosen)}")


@alerts_app.command("show")
@handle_errors
def show() -> None:
    """The ETFs being watched."""
    from backtestlab.services.etf_trend_alerts import get_selection

    chosen = get_selection()
    typer.echo(f"Watching {len(chosen)} ETFs: {' '.join(chosen)}")


@alerts_app.command("scan")
@handle_errors
def scan(
    final: Annotated[bool, typer.Option(help="The closing scan (always sends a summary).")] = False,
    notify: Annotated[
        bool, typer.Option("--notify/--no-notify", help="Send the result to Telegram.")
    ] = False,
) -> None:
    """Scan now with live Kite quotes (needs today's login). Prints; sends only with --notify."""
    from backtestlab.services.etf_trend_alerts import scan_today

    out = scan_today(get_settings(), final=final, notify=notify)
    typer.echo(out["message"])
    if notify and not out["notified"]:
        typer.secho("Nothing sent (no new trigger, or Telegram is not configured).", fg="yellow")


def _telegram(settings: Settings) -> TelegramNotifier:
    live = settings.live
    if not (live.telegram_bot_token and live.telegram_chat_id):
        fail("Set LIVE__TELEGRAM_BOT_TOKEN and LIVE__TELEGRAM_CHAT_ID in your env file first.")
    return TelegramNotifier(live.telegram_bot_token.get_secret_value(), live.telegram_chat_id)


@alerts_app.command("telegram-test")
@handle_errors
def telegram_test() -> None:
    """Send a test message to your Telegram chat (checks the bot token and chat id)."""
    tg = _telegram(get_settings())
    if tg.send("BacktestLab: Telegram is connected. ETF alerts and login links will arrive here."):
        typer.secho(f"Sent to chat {tg.chat_id}. Check Telegram.", fg=typer.colors.GREEN)
        return
    fail(
        f"Telegram did not accept the message ({tg.last_error}). 401: wrong bot token. "
        "400/403: wrong chat id, or you have not sent your bot a message yet."
    )


@alerts_app.command("doctor")
@handle_errors
def doctor() -> None:
    """Check everything is in place for tomorrow's alerts (sends nothing, asks Kite nothing)."""
    from backtestlab.services.etf_trend_doctor import doctor as run_checks

    checks = run_checks(get_settings())
    colors = {"OK": typer.colors.GREEN, "WARN": typer.colors.YELLOW, "FAIL": typer.colors.RED}
    for c in checks:
        typer.echo(f"{typer.style(f'{c.status:<4}', fg=colors[c.status])}  {c.name:<17} {c.detail}")
    failed = [c for c in checks if c.status == "FAIL"]
    if failed:
        typer.secho(f"{len(failed)} to fix before the alerts will work.", fg=typer.colors.RED)
        raise typer.Exit(1)
    typer.secho("Ready. Nothing to run each day: sign in when the nudge arrives.", fg="green")


@alerts_app.command("nudge")
@handle_errors
def nudge() -> None:
    """Send the Kite login link to Telegram now, as the 08:45 reminder does (marked [test])."""
    from urllib.parse import urlparse

    from backtestlab.scheduler.jobs import trend_login_reminder

    settings = get_settings()
    _telegram(settings)  # fails early with a clear message when Telegram is not configured
    host = urlparse(settings.live.public_url).hostname or ""
    if host in {"127.0.0.1", "localhost", "::1"}:
        typer.secho(
            f"LIVE__PUBLIC_URL is {settings.live.public_url}: the link will not open from your "
            "phone. Point it at your Tailscale / LAN address first.",
            fg=typer.colors.YELLOW,
        )
    trend_login_reminder(settings, force=True)
    typer.echo("Nudge sent. If nothing arrives, run `backtestlab alerts telegram-test` first.")
