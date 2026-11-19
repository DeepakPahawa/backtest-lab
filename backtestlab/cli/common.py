"""Shared CLI helpers."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import NoReturn

import typer

from backtestlab.settings import MissingCredentialsError


def fail(message: str, code: int = 1) -> NoReturn:
    typer.secho(f"error: {message}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code)


def handle_errors[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Turn expected errors (no Kite session, missing settings, bad input) into a clean
    one-line message and a non-zero exit, instead of a traceback."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        from backtestlab.data.derivatives import DerivativesError
        from backtestlab.data.instruments import UnknownInstrumentError
        from backtestlab.data.kite_auth import KiteAuthError, TokenExpiredError
        from backtestlab.data.kite_fetcher import FetchError
        from backtestlab.data.universe import UnknownUniverseError

        try:
            return fn(*args, **kwargs)
        except TokenExpiredError as exc:
            fail(str(exc), code=2)
        except (
            KiteAuthError,
            MissingCredentialsError,
            FetchError,
            UnknownInstrumentError,
            UnknownUniverseError,
            DerivativesError,
            FileNotFoundError,
            ValueError,
        ) as exc:
            fail(str(exc))

    return wrapper
