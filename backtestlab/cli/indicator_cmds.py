"""``backtestlab indicators ...``: list indicator plugins and compute one on stored data."""

from __future__ import annotations

import json
from typing import Annotated, Any, get_args, get_origin

import pandas as pd
import typer
from pydantic import ValidationError
from pydantic.fields import FieldInfo

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import _ctx, _exchange, _timeframe
from backtestlab.core import registry
from backtestlab.core.interfaces import Indicator

indicators_app = typer.Typer(help="List and compute indicators.", no_args_is_help=True)


def _type_name(field: FieldInfo) -> str:
    ann = field.annotation
    if get_origin(ann) is tuple:
        return f"comma-separated {get_args(ann)[0].__name__}s"
    text = getattr(ann, "__name__", None) or str(ann)
    return text.replace("typing.", "").replace("datetime.", "")


def _choices(field: FieldInfo) -> str:
    ann = field.annotation
    values = getattr(ann, "__members__", None)
    if values:
        return "{" + ",".join(m.value for m in values.values()) + "}"
    args = getattr(ann, "__args__", ())
    if args and all(isinstance(a, str) for a in args):
        return "{" + ",".join(args) + "}"
    return _type_name(field)


def _default(value: Any) -> str:
    if value is None:
        return "none"
    if isinstance(value, tuple):
        return ",".join(str(v) for v in value) or "()"
    return str(getattr(value, "value", value))


def param_rows(cls: type[Indicator[Any]]) -> list[tuple[str, str, str, str]]:
    """(name, default, type/choices, description) for each param."""
    return [
        (name, _default(f.default), _choices(f), f.description or "")
        for name, f in cls.params_model.model_fields.items()
    ]


@indicators_app.command("list")
def list_indicators(
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Every registered indicator with its params and defaults."""
    names = registry.indicators.names()
    if as_json:
        info = [registry.indicators.describe(n).to_dict() for n in names]
        typer.echo(json.dumps(info, indent=2, default=str))
        return
    for name in names:
        cls = registry.indicators.get(name)
        typer.secho(f"{name.upper():<6} {cls.summary().replace('``', '')}", bold=True)
        rows = param_rows(cls)
        width = max((len(r[0]) + len(r[1]) + 1 for r in rows), default=0)
        for pname, default, kind, desc in rows:
            text = f"{pname}={default}"
            typer.echo(f"    --{text:<{width}}  {kind}" + (f"  {desc}" if desc else ""))
        typer.echo("")


def parse_params(args: list[str]) -> dict[str, Any]:
    """``["--length", "14", "--source=hlc3", "--bands", "1,2"]`` -> raw params dict."""
    out: dict[str, Any] = {}
    i = 0
    while i < len(args):
        tok = args[i]
        if not tok.startswith("--") or len(tok) <= 2:
            raise typer.BadParameter(f"Unexpected argument {tok!r}; use --name value")
        key, eq, value = tok[2:].partition("=")
        if not eq:
            if i + 1 < len(args) and not args[i + 1].startswith("--"):
                value = args[i + 1]
                i += 1
            else:
                value = "true"
        key = key.replace("-", "_")
        out[key] = [v.strip() for v in value.split(",") if v.strip()] if "," in value else value
        i += 1
    return out


@indicators_app.command(
    "compute",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@handle_errors
def compute(
    ctx: typer.Context,
    symbol: Annotated[str, typer.Argument(help="Trading symbol, e.g. RELIANCE.")],
    timeframe: Annotated[str, typer.Argument(help="1H/H1, 4H/H4, 1D/D1, 1W/W1, 1M/MN1.")],
    indicator: Annotated[str, typer.Argument(help="Indicator name, e.g. RSI.")],
    exchange: Annotated[str, typer.Option("--exchange", "-x")] = "NSE",
    tail: Annotated[int, typer.Option(help="Rows to print.")] = 10,
) -> None:
    """Compute INDICATOR on stored SYMBOL bars; params as options (``--length 14``).

    Example: ``backtestlab indicators compute RELIANCE H4 RSI --length 14 --source hlc3``.
    """
    try:
        cls = registry.indicators.get(indicator.lower())
    except registry.UnknownPluginError as exc:
        fail(str(exc))
    try:
        ind = cls.from_config(parse_params(list(ctx.args)))
    except ValidationError as exc:
        msgs = "; ".join(
            f"--{'.'.join(str(p) for p in e['loc']) or 'params'}: {e['msg']}" for e in exc.errors()
        )
        fail(f"Invalid {indicator.upper()} params: {msgs}")

    c = _ctx()
    key = f"{_exchange(exchange).value}:{symbol.upper()}"
    tf = _timeframe(timeframe)
    info = c.store.series_info(key, tf.base)
    if info is None:
        fail(f"No stored {tf.base.value} data for {key}; fetch it with `backtestlab data fetch`")
    bars = c.loader.load(info.instrument, tf)
    values = ind.compute(bars)
    frame = values.to_frame() if isinstance(values, pd.Series) else values
    shown = pd.concat([bars[["close"]], frame], axis=1).tail(tail)
    shown.index = pd.DatetimeIndex(shown.index).strftime("%Y-%m-%d %H:%M")
    shown.index.name = "bar_start"

    params = ", ".join(f"{k}={_default(v)}" for k, v in ind.params.model_dump().items())
    typer.secho(f"{ind.name.upper()}({params}) on {key} {tf.value}", bold=True)
    resolve = getattr(ind, "resolve_anchor", None)
    if resolve is not None:
        typer.echo(f"anchor used: {resolve(bars)}")
    typer.echo(shown.to_string(float_format=lambda v: f"{v:.4f}"))
    valid = int(frame.notna().all(axis=1).sum())
    typer.echo(f"({len(bars)} bars, {valid} valid, warm-up {ind.warmup_bars} bars)")


__all__ = ["indicators_app"]
