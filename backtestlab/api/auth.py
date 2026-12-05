"""Bearer-token authentication for the API.

When ``API_TOKEN`` is set, every request must send ``Authorization: Bearer <API_TOKEN>``,
except the few paths a browser opens without headers: the health check and the Kite login
redirect / callback (those only start or finish Zerodha's own login). Without ``API_TOKEN`` the
API is open, which is only acceptable on 127.0.0.1, and the API refuses to start in live mode.
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Header, HTTPException, Request

from backtestlab.settings import Settings, get_settings

PUBLIC_PATHS = frozenset({"/health", "/kite/login", "/kite/callback"})


class InsecureConfigError(RuntimeError):
    pass


def check_config(settings: Settings) -> None:
    """Refuse to serve real-money trading without authentication."""
    live = settings.live
    if live.enabled and live.mode == "live" and not settings.api_token:
        raise InsecureConfigError(
            "LIVE__MODE=live needs API_TOKEN set: the API can arm and trigger real orders."
        )
    if settings.api_token and len(settings.api_token.get_secret_value()) < 24:
        raise InsecureConfigError("API_TOKEN must be at least 24 characters (use a random one).")


def require_token(request: Request, authorization: Annotated[str | None, Header()] = None) -> None:
    token = get_settings().api_token
    if token is None or request.url.path in PUBLIC_PATHS:
        return
    scheme, _, given = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(
        given.encode(), token.get_secret_value().encode()
    ):
        raise HTTPException(
            status_code=401,
            detail="Missing or wrong API token",
            headers={"WWW-Authenticate": "Bearer"},
        )
