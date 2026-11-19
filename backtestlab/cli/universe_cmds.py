"""``backtestlab universe ...``: sector map, index constituents and universe resolution."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Annotated, Any

import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import Ctx, _ctx
from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.models import Instrument
from backtestlab.data.derivatives import FuturesExpiry, OptionExpiry, derivative_exchange
from backtestlab.data.sector_map import INDICES, SectorMap
from backtestlab.data.timeutil import now_ist
from backtestlab.data.universe import (
    ResolvedUniverse,
    StoreBars,
    UniverseResolver,
    UniverseSpec,
)

universe_app = typer.Typer(
    help="Universes: stocks by index / industry / sector, futures and options.",
    no_args_is_help=True,
)

Multi = Annotated[list[str] | None, typer.Option()]


def _date(text: str | None) -> date:
    if not text:
        return now_ist().date()
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise typer.BadParameter(f"{text!r} is not YYYY-MM-DD", param_hint="--date") from None


def _sectors(ctx: Ctx) -> SectorMap:
    sm = SectorMap(ctx.db)
    if sm.ensure_seeded():
        typer.secho(
            "Loaded the bundled NSE index snapshots; refresh with `backtestlab universe sync`.",
            fg=typer.colors.CYAN,
            err=True,
        )
    return sm


def _live_spot(ctx: Ctx) -> Any:
    """ATM fallback: Kite LTP, only for today and only when a session is already cached."""
    today = now_ist().date()

    def spot(inst: Instrument, on: date) -> float | None:
        if on != today:
            return None
        try:
            quote = ctx.kite.ltp([inst.key])
            return float(quote[inst.key]["last_price"])
        except Exception:
            return None

    return spot


def _split(values: list[str] | None) -> list[str]:
    """Repeated options, each optionally comma-separated (industry names have no commas)."""
    out: list[str] = []
    for v in values or []:
        out += [p.strip() for p in v.split(",") if p.strip()]
    return out


def _build_spec(
    spec_file: Path | None,
    segment: str | None,
    exchange: str | None,
    index: list[str] | None,
    industry: list[str] | None,
    sector: list[str] | None,
    macro_sector: list[str] | None,
    symbol: list[str] | None,
    exclude: list[str] | None,
    min_avg_volume: float | None,
    min_price: float | None,
    max_price: float | None,
    expiry: str | None,
    expiry_offset: int | None,
    roll_days: int | None,
    roll_cost_bps: float | None,
    strikes: str | None,
    option_type: list[str] | None,
    spot: float | None,
) -> UniverseSpec:
    data: dict[str, Any] = UniverseSpec.load(spec_file).model_dump(mode="json") if spec_file else {}

    def put(section: str, key: str, value: Any) -> None:
        if value not in (None, []):
            data.setdefault(section, {})
            existing = data[section].get(key)
            if isinstance(value, list) and isinstance(existing, list):
                value = existing + [v for v in value if v not in existing]
            data[section][key] = value

    if segment:
        data["segment"] = segment.upper()
    if exchange:
        data["exchange"] = exchange.upper()
    put("include", "indices", [i for i in index or []])
    put("include", "industries", _split(industry))
    put("include", "sectors", _split(sector))
    put("include", "macro_sectors", _split(macro_sector))
    put("include", "symbols", [s.upper() for s in _split(symbol)])
    put("exclude", "symbols", [s.upper() for s in _split(exclude)])
    put("filters", "min_avg_volume", min_avg_volume)
    put("filters", "min_price", min_price)
    put("filters", "max_price", max_price)
    seg = str(data.get("segment", "EQUITY")).upper()
    if expiry:
        if seg == Segment.FUTURES.value:
            put("futures", "expiry", FuturesExpiry(expiry.lower()).value)
        elif seg == Segment.OPTIONS.value:
            put("options", "expiry", OptionExpiry(expiry.lower()).value)
        else:
            raise typer.BadParameter("--expiry applies to FUTURES or OPTIONS")
    put("options", "expiry_offset", expiry_offset)
    put("futures", "roll_days_before_expiry", roll_days)
    put("futures", "roll_cost_bps", roll_cost_bps)
    if strikes:
        data.setdefault("options", {})["strikes"] = _split([strikes])
    if option_type:
        data.setdefault("options", {})["option_types"] = [t.upper() for t in _split(option_type)]
    put("options", "underlying_price", spot)
    return UniverseSpec.from_dict(data)


def _row(item: Any, segment: Segment) -> dict[str, Any]:
    inst: Instrument = item.instrument
    row: dict[str, Any] = {"key": inst.key}
    if segment is Segment.FUTURES:
        row |= {"underlying": item.underlying, "expiry": str(inst.expiry)}
        if "roll_on" in item.detail:
            row["roll_on"] = str(item.detail["roll_on"])
        if inst.tradingsymbol.endswith("-CONT"):
            row["contract"] = item.detail.get("contract")
    elif segment is Segment.OPTIONS:
        row |= {
            "underlying": item.underlying,
            "expiry": str(inst.expiry),
            "strike": inst.strike,
            "type": inst.option_type.value if inst.option_type else None,
            "pos": "ATM" if item.detail["offset"] == 0 else f"ATM{item.detail['offset']:+d}",
            "spot": item.detail["spot"],
        }
    row |= {"lot": inst.lot_size, "tick": inst.tick_size}
    if segment is not Segment.INDEX:
        row["industry"] = inst.industry or ""
    if "close" in item.detail:
        row |= {"close": item.detail["close"], "avg_volume": round(item.detail["avg_volume"])}
    return row


def _print(res: ResolvedUniverse, as_json: bool, verbose: bool) -> None:
    rows = [_row(i, res.spec.segment) for i in res.items]
    if as_json:
        payload = {
            "date": res.on.isoformat(),
            "spec": res.spec.to_dict()["universe"],
            "instruments": rows,
            "skipped": res.skipped,
            "notes": res.notes,
        }
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    for note in res.notes:
        typer.secho(f"note: {note}", fg=typer.colors.YELLOW, err=True)
    if rows:
        cols = list(rows[0])
        width = {c: max(len(c), *(len(_fmt(r.get(c))) for r in rows)) for c in cols}
        typer.secho("  ".join(c.upper().ljust(width[c]) for c in cols).rstrip(), bold=True)
        for r in rows:
            typer.echo("  ".join(_fmt(r.get(c)).ljust(width[c]) for c in cols).rstrip())
    seg = res.spec.segment.value.lower()
    typer.echo(f"({len(rows)} {seg} instrument(s) on {res.on}; {len(res.skipped)} skipped)")
    if res.skipped:
        if verbose:
            for sym, why in sorted(res.skipped.items()):
                typer.echo(f"  skipped {sym}: {why}", err=True)
        else:
            typer.echo("  use --verbose to see why each was skipped", err=True)
    if res.spec.segment in (Segment.FUTURES, Segment.OPTIONS) and res.spec.include.indices:
        fno = [
            d.fno
            for d in INDICES
            if d.fno and d.name in {i.upper() for i in res.spec.include.indices}
        ]
        if fno:
            typer.echo(
                f"  these are the constituents' contracts; for the index itself use "
                f"--symbol {fno[0]}",
                err=True,
            )


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


# --------------------------------------------------------------------------- commands


@universe_app.command("show")
@handle_errors
def show(
    index: Annotated[
        list[str] | None, typer.Option("--index", "-i", help='Index name, e.g. "NIFTY 500".')
    ] = None,
    industry: Annotated[
        list[str] | None, typer.Option("--industry", help="NSE industry (repeatable).")
    ] = None,
    sector: Multi = None,
    macro_sector: Multi = None,
    symbol: Annotated[
        list[str] | None,
        typer.Option("--symbol", "-s", help="Symbols / F&O underlyings, e.g. BANKNIFTY."),
    ] = None,
    exclude: Annotated[list[str] | None, typer.Option(help="Symbols to drop.")] = None,
    segment: Annotated[
        str | None, typer.Option(help="EQUITY (default), FUTURES, OPTIONS or INDEX.")
    ] = None,
    exchange: Annotated[str | None, typer.Option(help="NSE (default) or BSE.")] = None,
    on: Annotated[
        str | None, typer.Option("--date", "-d", help="Resolve as of YYYY-MM-DD.")
    ] = None,
    min_avg_volume: Annotated[float | None, typer.Option()] = None,
    min_price: Annotated[float | None, typer.Option()] = None,
    max_price: Annotated[float | None, typer.Option()] = None,
    expiry: Annotated[
        str | None,
        typer.Option(help="Futures: near|next|far|continuous. Options: weekly|monthly."),
    ] = None,
    expiry_offset: Annotated[
        int | None, typer.Option(help="Options: 0 = nearest expiry, 1 = the next, ...")
    ] = None,
    roll_days: Annotated[
        int | None, typer.Option(help="Futures: roll N trading days before expiry.")
    ] = None,
    roll_cost_bps: Annotated[float | None, typer.Option(help="Futures: cost per roll leg.")] = None,
    strikes: Annotated[
        str | None, typer.Option(help='Options: e.g. "ATM" or "ATM-2,ATM,ATM+2".')
    ] = None,
    option_type: Annotated[
        list[str] | None, typer.Option("--type", help="Options: CE, PE or CE,PE.")
    ] = None,
    spot: Annotated[
        float | None, typer.Option(help="Options: underlying price for ATM (default: stored).")
    ] = None,
    spec_file: Annotated[
        Path | None, typer.Option("--spec", help="Universe spec YAML; flags add to it.")
    ] = None,
    save_spec: Annotated[
        Path | None, typer.Option(help="Write the effective spec to this YAML file.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Resolve a universe into concrete instruments.

    \b
    backtestlab universe show --industry "Automobile and Auto Components"
    backtestlab universe show --index "NIFTY 500" --industry "Information Technology"
    backtestlab universe show --index "NIFTY BANK" --segment FUTURES
    backtestlab universe show --symbol BANKNIFTY --segment OPTIONS --expiry weekly --type CE
    """
    ctx = _ctx()
    try:
        spec = _build_spec(
            spec_file,
            segment,
            exchange,
            index,
            industry,
            sector,
            macro_sector,
            symbol,
            exclude,
            min_avg_volume,
            min_price,
            max_price,
            expiry,
            expiry_offset,
            roll_days,
            roll_cost_bps,
            strikes,
            option_type,
            spot,
        )
    except ValueError as exc:  # includes pydantic's ValidationError
        fail(str(exc))
    if save_spec:
        save_spec.write_text(spec.to_yaml())
        typer.echo(f"Saved spec to {save_spec}", err=True)
    sectors = _sectors(ctx)
    for ex in _needed_exchanges(spec):
        if ctx.master.latest_as_of(ex) is None:
            fail(f"No {ex.value} instruments stored. Run `backtestlab data instruments sync`.")
    resolver = UniverseResolver(
        ctx.master,
        sectors,
        bars=StoreBars(ctx.store),
        spot=_live_spot(ctx),
        data_dir=ctx.settings.data_dir,
    )
    res = resolver.resolve(spec, _date(on))
    _print(res, as_json, verbose)


def _needed_exchanges(spec: UniverseSpec) -> list[Exchange]:
    if spec.segment in (Segment.EQUITY, Segment.INDEX):
        return [spec.exchange]
    return [derivative_exchange(spec.exchange)]


@universe_app.command("sync")
@handle_errors
def sync(
    names: Annotated[
        list[str] | None, typer.Argument(help="Indices to download (default: all known).")
    ] = None,
    as_of: Annotated[str | None, typer.Option(help="Snapshot date (default: today).")] = None,
) -> None:
    """Download current NSE constituents (with industries) as a new dated snapshot."""
    ctx = _ctx()
    result = SectorMap(ctx.db).sync(names or None, _date(as_of))
    bad = 0
    for name, n in result.items():
        if isinstance(n, int):
            typer.echo(f"{name}: {n} members")
        else:
            bad += 1
            typer.secho(f"{name}: failed: {n}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1 if bad else 0)


@universe_app.command("import")
@handle_errors
def import_csv(
    path: Annotated[Path, typer.Argument(help="NSE-format constituents CSV.")],
    index: Annotated[str, typer.Option("--index", "-i", help="Index it lists.")],
    as_of: Annotated[str, typer.Option(help="Date the list was valid (YYYY-MM-DD).")],
) -> None:
    """Import a constituents CSV (e.g. a historical one) as a dated snapshot."""
    ctx = _ctx()
    sm = _sectors(ctx)
    n = sm.import_csv(path, index, _date(as_of))
    typer.echo(f"{index}: {n} members as of {as_of}")


@universe_app.command("overrides")
@handle_errors
def overrides(
    path: Annotated[Path, typer.Argument(help="YAML or CSV of symbol -> industry/sector.")],
) -> None:
    """Load manual industry / sector overrides (they win over NSE data field by field)."""
    ctx = _ctx()
    n = _sectors(ctx).import_overrides(path)
    typer.echo(f"Loaded {n} override(s) from {path}")


@universe_app.command("indices")
@handle_errors
def indices(
    index: Annotated[str | None, typer.Argument(help="Only this index.")] = None,
) -> None:
    """List stored constituent snapshots (index, as_of, source, members)."""
    ctx = _ctx()
    snaps = _sectors(ctx).snapshots(index)
    if not snaps:
        fail("No snapshots stored")
    width = max(len(s["index_name"]) for s in snaps)
    for s in snaps:
        typer.echo(f"{s['index_name']:<{width}}  {s['as_of']}  {s['source']:<12} {s['members']:>4}")


@universe_app.command("industries")
@handle_errors
def industries(
    level: Annotated[str, typer.Option(help="industry, sector or macro_sector.")] = "industry",
    index: Annotated[str | None, typer.Option("--index", "-i")] = None,
    on: Annotated[str | None, typer.Option("--date", "-d")] = None,
) -> None:
    """List industries (or sectors / macro sectors) with stock counts."""
    ctx = _ctx()
    sm = _sectors(ctx)
    day = _date(on)
    if index:
        m = sm.members(index, day)
        if m is None:
            fail(f"No constituents stored for {index!r}")
        classes = sm.classify_all(day)
        counts: dict[str, int] = {}
        for sym in m.symbols:
            v = getattr(classes[sym], level, None) if sym in classes else None
            counts[v or "(unclassified)"] = counts.get(v or "(unclassified)", 0) + 1
        labels = dict(sorted(counts.items()))
    else:
        labels = sm.labels(level, day)
    width = max((len(k) for k in labels), default=0)
    for k, n in labels.items():
        typer.echo(f"{k:<{width}}  {n:>4}")


__all__ = ["universe_app"]
