"""Errors, the per-call data context and JSON helpers shared by the services."""

from __future__ import annotations

import json
import math
from datetime import date, datetime, time
from typing import Any

import pandas as pd

from backtestlab.core.market import IST


class ServiceError(ValueError):
    """Bad request or unmet precondition; ``status`` is the HTTP code the API answers with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class NotFoundError(ServiceError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 404)


def get_ctx() -> Any:
    """A fresh lazily-built data context (the same one the CLI uses)."""
    from backtestlab.cli.data_cmds import Ctx
    from backtestlab.settings import get_settings

    return Ctx(get_settings())


def day_start(value: date | str | None) -> datetime | None:
    if value is None or value == "":
        return None
    d = value if isinstance(value, date) else date.fromisoformat(str(value))
    return datetime.combine(d, time(0, 0), tzinfo=IST)


def records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """DataFrame rows as JSON-safe dicts (ISO timestamps, NaN -> null)."""
    if df.empty:
        return []
    df = df.copy()
    for col in df.columns:
        if isinstance(df[col].dtype, pd.DatetimeTZDtype):  # to_json would convert these to UTC
            df[col] = df[col].map(lambda t: None if pd.isna(t) else t.isoformat())
    out: list[dict[str, Any]] = json.loads(df.to_json(orient="records", date_format="iso"))
    return out


def clean[T](value: T) -> T:
    """Make a nested value JSON-safe: NaN/inf -> None, numpy scalars -> python, dates -> ISO."""
    out: T = _clean(value)
    return out


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(v) for v in value]
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(getattr(value, "value", value))
