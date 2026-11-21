"""``backtestlab patterns ...``: list detectors, scan a universe, chart a pattern, statistics."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from pathlib import Path
from typing import Annotated, Any

import pandas as pd
import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import Ctx, _csv, _ctx, _exchange, _timeframe
from backtestlab.cli.indicator_cmds import param_rows
from backtestlab.core import registry
from backtestlab.core.market import IST
from backtestlab.data.universe import load_universe

patterns_app = typer.Typer(
    help="Chart & candlestick pattern detection, charts and statistics.", no_args_is_help=True
)


def _day(text: str | None, hint: str) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.combine(date.fromisoformat(text), time(0, 0), tzinfo=IST)
    except ValueError:
        raise typer.BadParameter(f"{text!r} is not YYYY-MM-DD", param_hint=hint) from None


def _coerce(value: str) -> Any:
    low = value.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("none", "null"):
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def _overrides(sets: list[str] | None, names: list[str]) -> dict[str, dict[str, Any]]:
    """``--set tolerance_pct=3`` (every detector with that param) or
    ``--set double_top.tolerance_pct=3`` (one detector)."""
    out: dict[str, dict[str, Any]] = {}
    for raw in sets or []:
        key, eq, value = raw.partition("=")
        if not eq:
            raise typer.BadParameter(f"{raw!r}; use KEY=VALUE", param_hint="--set")
        det, dot, field = key.strip().rpartition(".")
        targets = [det] if dot else names
        hit = False
        for n in targets:
            if field in registry.patterns.get(n).params_model.model_fields:
                out.setdefault(n, {})[field] = _coerce(value.strip())
                hit = True
        if not hit:
            raise typer.BadParameter(
                f"no selected detector has a param {field!r}", param_hint="--set"
            )
    return out


def _sectors(ctx: Ctx) -> dict[str, Any]:
    from backtestlab.data.sector_map import SectorMap

    try:
        sm = SectorMap(ctx.db)
        sm.ensure_seeded()
        return dict(sm.classify_all())
    except Exception:  # classification is a nice-to-have for statistics
        return {}


def _store(ctx: Ctx) -> Any:
    from backtestlab.patterns.stats import PatternStore

    return PatternStore(ctx.db)


@patterns_app.command("list")
def list_patterns(
    kind: Annotated[str | None, typer.Option("--kind", "-k", help="chart or candlestick.")] = None,
    verbose: Annotated[bool, typer.Option("--params", help="Show each detector's params.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Every registered pattern detector and the events it emits."""
    names = [n for n in registry.patterns.names() if kind in (None, registry.patterns.get(n).kind)]
    if as_json:
        info = [
            {**registry.patterns.describe(n).to_dict(), "emits": registry.patterns.get(n).patterns}
            for n in names
        ]
        typer.echo(json.dumps(info, indent=2, default=str))
        return
    for group in ("chart", "candlestick"):
        members = [n for n in names if registry.patterns.get(n).kind == group]
        if not members:
            continue
        typer.secho(f"{group} patterns ({len(members)})", bold=True)
        width = max(len(n) for n in members)
        for n in members:
            cls = registry.patterns.get(n)
            typer.echo(f"  {n:<{width}}  {cls.summary()}")
            if verbose:
                for pname, default, kind_, desc in param_rows(cls):  # type: ignore[arg-type]
                    typer.echo(f"      {pname}={default}  {kind_}  {desc}")
        typer.echo("")


@patterns_app.command("scan")
@handle_errors
def scan(
    universe: Annotated[
        str | None, typer.Option("--universe", "-u", help="Universe name, e.g. NIFTY50.")
    ] = None,
    symbols: Annotated[
        str | None, typer.Option("--symbols", "-s", help="Comma-separated symbols instead.")
    ] = None,
    timeframe: Annotated[
        str, typer.Option("--tf", "-t", help="1H/H1, 4H/H4, 1D/D1, 1W/W1, 1M/MN1.")
    ] = "1D",
    since: Annotated[
        str | None, typer.Option(help="Only patterns confirmed on/after YYYY-MM-DD.")
    ] = None,
    until: Annotated[str | None, typer.Option(help="...and on/before YYYY-MM-DD.")] = None,
    pattern: Annotated[
        list[str] | None, typer.Option("--pattern", "-p", help="Detector or event name.")
    ] = None,
    kind: Annotated[
        str, typer.Option("--kind", "-k", help="chart, candlestick or all (without --pattern).")
    ] = "chart",
    sets: Annotated[
        list[str] | None,
        typer.Option("--set", help="Detector param: KEY=VALUE or DETECTOR.KEY=VALUE."),
    ] = None,
    horizon: Annotated[int, typer.Option(help="Bars to judge each outcome over.")] = 20,
    min_confidence: Annotated[float, typer.Option(help="Drop weaker patterns.")] = 0.0,
    exchange: Annotated[str, typer.Option("--exchange", "-x")] = "NSE",
    save: Annotated[bool, typer.Option(help="Store events and outcomes for stats/charts.")] = True,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Detect patterns on stored bars of a universe and list them.

    Example: ``backtestlab patterns scan --universe NIFTY50 --tf D1 --since 2024-01-01``.
    """
    from backtestlab.patterns.scan import scan_bars, select_detectors

    if kind not in ("chart", "candlestick", "all"):
        raise typer.BadParameter(f"{kind!r}; use chart, candlestick or all", param_hint="--kind")
    c = _ctx()
    if symbols:
        syms = [s.upper() for s in _csv(symbols)]
    elif universe:
        syms = load_universe(universe, c.settings.data_dir)
    else:
        fail("give --universe NAME or --symbols A,B")
    tf = _timeframe(timeframe)
    ex = _exchange(exchange)
    start, end = _day(since, "--since"), _day(until, "--until")
    try:
        names = [d.name for d in select_detectors(pattern or [], kind)]
        dets = select_detectors(names, None, _overrides(sets, names))
    except registry.UnknownPluginError as exc:
        fail(str(exc))
    classes = _sectors(c)
    found: list[tuple[str, str, Any]] = []
    missing: list[str] = []
    for sym in syms:
        key = f"{ex.value}:{sym}"
        info = c.store.series_info(key, tf.base)
        if info is None:
            missing.append(sym)
            continue
        bars = c.loader.load(info.instrument, tf)
        for f in scan_bars(bars, dets, since=start, horizon=horizon, min_confidence=min_confidence):
            if end is not None and f.event.timestamp.date() > end.date():
                continue
            found.append((key, sym, f))

    ids = _save(c, found, tf.value, classes) if save and found else [None] * len(found)
    found_ids = sorted(
        zip(ids, found, strict=True), key=lambda x: (x[1][2].event.timestamp, x[1][1])
    )
    if as_json:
        rows = [
            {
                "id": rid,
                "symbol": sym,
                "timeframe": tf.value,
                **f.event.model_dump(mode="json"),
                "outcome": f.outcome.outcome.value,
            }
            for rid, (_key, sym, f) in found_ids
        ]
        typer.echo(json.dumps({"patterns": rows, "missing": missing}, indent=2, default=str))
        return
    scope = universe.upper() if universe and not symbols else ",".join(syms)
    typer.secho(
        f"{len(found)} pattern(s) on {scope} {tf.value}"
        + (f" since {since}" if since else "")
        + f" ({len(syms) - len(missing)}/{len(syms)} symbols with data)",
        bold=True,
    )
    _print_table(found_ids, intraday=tf.is_intraday, saved=save)
    if missing:
        typer.secho(
            f"No stored {tf.base.value} data for {len(missing)} symbol(s): "
            + ", ".join(missing[:15])
            + (" ..." if len(missing) > 15 else "")
            + " (fetch with `backtestlab data fetch`)",
            fg=typer.colors.YELLOW,
            err=True,
        )


def _save(c: Ctx, found: list[tuple[str, str, Any]], tf: str, classes: dict[str, Any]) -> list[Any]:
    from backtestlab.patterns.stats import PatternRecord

    records = []
    for key, sym, f in found:
        cls = classes.get(sym)
        records.append(
            PatternRecord(
                instrument_key=key,
                symbol=sym,
                timeframe=tf,
                detector=f.detector.name,
                kind=f.detector.kind,
                event=f.event,
                outcome=f.outcome,
                params=f.detector.params.model_dump(mode="json"),
                industry=getattr(cls, "industry", None),
                sector=getattr(cls, "sector", None),
            )
        )
    return list(_store(c).save(records))


def _print_table(found_ids: list[Any], *, intraday: bool, saved: bool) -> None:
    if not found_ids:
        return
    fmt = "{:>6}  {:<16}  {:<12}  {:<26}  {:<8}  {:>10}  {:>10}  {:>10}  {:>4}  {}"
    head = ("ID", "CONFIRMED", "SYMBOL", "PATTERN", "BIAS", "LEVEL", "TARGET", "STOP", "CONF")
    typer.echo(fmt.format(*head, "OUTCOME"))
    for rid, (_key, sym, f) in found_ids:
        e = f.event
        when = e.timestamp.strftime("%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d")
        typer.echo(
            fmt.format(
                "-" if rid is None else rid,
                when,
                sym,
                e.pattern,
                e.bias,
                _num(e.level),
                _num(e.target),
                _num(e.invalidation),
                f"{e.confidence:.2f}",
                f.outcome.outcome.value,
            )
        )
    if saved:
        typer.echo("\nOpen a chart: backtestlab patterns chart ID")


def _num(v: float | None) -> str:
    return "-" if v is None else f"{v:,.2f}"


@patterns_app.command("chart")
@handle_errors
def chart(
    pattern_id: Annotated[int, typer.Argument(help="Pattern ID from `patterns scan`.")],
    out: Annotated[Path | None, typer.Option("--out", "-o", help="HTML file to write.")] = None,
    open_browser: Annotated[bool, typer.Option("--open/--no-open", help="Open it.")] = True,
    pad: Annotated[int, typer.Option(help="Bars shown before and after the pattern.")] = 30,
) -> None:
    """Plot a stored pattern on a candlestick chart (HTML) and open it."""
    from backtestlab.core.timeframe import Timeframe
    from backtestlab.patterns.plot import plot_pattern, save_chart

    c = _ctx()
    rec = _store(c).get(pattern_id)
    if rec is None:
        fail(f"No pattern with ID {pattern_id}; run `backtestlab patterns scan` first")
    tf = Timeframe.parse(rec.timeframe)
    info = c.store.series_info(rec.instrument_key, tf.base)
    if info is None:
        fail(f"No stored {tf.base.value} data for {rec.instrument_key}")
    bars = c.loader.load(info.instrument, tf)
    e = rec.event
    title = (
        f"#{pattern_id} {rec.symbol} {tf.value}: {e.pattern} ({e.bias}), "
        f"confirmed {e.timestamp:%Y-%m-%d %H:%M}, outcome {rec.outcome.outcome.value}"
    )
    fig = plot_pattern(bars, e, pad=pad, title=title)
    day = e.timestamp.strftime("%Y%m%d")
    path = (
        out or c.settings.data_dir / "charts" / f"{pattern_id}_{rec.symbol}_{e.pattern}_{day}.html"
    )
    save_chart(fig, path)
    typer.echo(title)
    for p in e.points:
        typer.echo(f"  {p.label:<16} {p.timestamp:%Y-%m-%d %H:%M}  {p.price:,.2f}")
    typer.echo(
        f"  level {_num(e.level)}  target {_num(e.target)}  invalidation {_num(e.invalidation)}"
        f"  confidence {e.confidence:.2f}"
    )
    typer.echo(f"Chart: {path}")
    if open_browser:
        typer.launch(str(Path(path).resolve()))


@patterns_app.command("stats")
@handle_errors
def stats(
    by: Annotated[
        str, typer.Option(help="Group by: pattern,timeframe,industry,sector,direction,symbol.")
    ] = "pattern,timeframe",
    pattern: Annotated[list[str] | None, typer.Option("--pattern", "-p")] = None,
    timeframe: Annotated[str | None, typer.Option("--tf", "-t")] = None,
    industry: Annotated[str | None, typer.Option()] = None,
    min_count: Annotated[int, typer.Option(help="Hide groups with fewer patterns.")] = 1,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Success rate of stored patterns (target before invalidation within the horizon)."""
    c = _ctx()
    tf = _timeframe(timeframe).value if timeframe else None
    df = _store(c).stats(tuple(_csv(by)), patterns=pattern or (), timeframe=tf, industry=industry)
    df = df[df["n"] >= min_count]
    if as_json:
        typer.echo(df.to_json(orient="records", indent=2))
        return
    if df.empty:
        typer.echo("No stored patterns match; run `backtestlab patterns scan` first.")
        return
    shown = df.copy()
    shown["success_rate"] = shown["success_rate"].map(lambda v: "-" if pd.isna(v) else f"{v:.0%}")
    shown["avg_bars"] = shown["avg_bars"].map(lambda v: "-" if pd.isna(v) else f"{v:.1f}")
    typer.echo(shown.to_string(index=False))


__all__ = ["patterns_app"]
