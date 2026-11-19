"""``backtestlab kite ...``: Kite Connect login session."""

from __future__ import annotations

import webbrowser
from typing import Annotated

import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.data.kite_auth import (
    KiteAuth,
    TokenExpiredError,
    new_state,
    parse_request_token,
    wait_for_callback,
)
from backtestlab.data.timeutil import now_ist
from backtestlab.settings import get_settings

kite_app = typer.Typer(help="Kite Connect login session.", no_args_is_help=True)


@kite_app.command("login")
@handle_errors
def login(
    callback: Annotated[
        bool,
        typer.Option(
            "--callback/--no-callback",
            help="Receive the request token on a local /kite/callback server (default), "
            "or paste it at a prompt.",
        ),
    ] = True,
    request_token: Annotated[
        str | None,
        typer.Option(help="Skip the browser: a request_token (or redirect URL) you already have."),
    ] = None,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the browser.")
    ] = True,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for the callback.")] = 300.0,
) -> None:
    """Log in to Kite and cache today's access token (expires ~06:00 IST tomorrow)."""
    settings = get_settings()
    auth = KiteAuth.from_settings(settings)
    if request_token:
        token = parse_request_token(request_token)
    else:
        state = new_state()
        url = auth.login_url(state)
        typer.echo(f"Open this URL and sign in to Kite:\n\n  {url}\n")
        if open_browser:
            webbrowser.open(url)
        if callback:
            host, port = settings.kite_callback_host, settings.kite_callback_port
            typer.echo(
                f"Waiting for the redirect on http://{host}:{port}/kite/callback "
                f"(your Kite app's redirect URL must point there; or rerun with --no-callback)"
            )
            token = wait_for_callback(host, port, state=state, timeout=timeout)
        else:
            pasted = typer.prompt(
                "Paste the request_token, or the whole URL you were redirected to",
                hide_input=True,
            )
            token = parse_request_token(pasted, expected_state=state)
    session = auth.complete_login(token)
    typer.secho(
        f"Logged in as {session.user_id}. Session valid until "
        f"{session.expires_at:%Y-%m-%d %H:%M} IST.",
        fg=typer.colors.GREEN,
    )


@kite_app.command("status")
@handle_errors
def status(
    check: Annotated[
        bool, typer.Option(help="Also verify the token with Kite (profile call).")
    ] = False,
) -> None:
    """Show whether a valid Kite session is cached."""
    auth = KiteAuth.from_settings(get_settings())
    cached = auth.cache.load()
    if cached is None:
        fail("Not logged in. Run `backtestlab kite login`.")
    state = "EXPIRED" if cached.is_expired(now_ist()) else "valid"
    typer.echo(
        f"user={cached.user_id} login={cached.login_at:%Y-%m-%d %H:%M} IST "
        f"expires={cached.expires_at:%Y-%m-%d %H:%M} IST status={state}"
    )
    if state == "EXPIRED":
        raise typer.Exit(1)
    if check:
        from kiteconnect import exceptions as kex

        try:
            profile = auth.client().profile()
        except kex.TokenException as exc:
            raise TokenExpiredError("Kite rejected the cached token") from exc
        typer.secho(f"Kite says: OK ({profile.get('user_name', '')})", fg=typer.colors.GREEN)


@kite_app.command("logout")
@handle_errors
def logout() -> None:
    """Forget the cached session."""
    KiteAuth.from_settings(get_settings()).logout()
    typer.echo("Cached Kite session removed.")
