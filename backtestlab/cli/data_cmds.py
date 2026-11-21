"""``backtestlab data ...``: instrument master, historical fetch, store, quality."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any

import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.core.enums import Exchange, OptionType, Segment
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar, load_calendar
from backtestlab.data.db import MetaDB
from backtestlab.data.instruments import DEFAULT_EXCHANGES, InstrumentMaster
from backtestlab.data.kite_fetcher import (
    BulkFetcher,
    FetchTask,
    JobResult,
    KiteFetcher,
    build_tasks,
)
from backtestlab.data.quality import QualityIssue, check_series, save_report
from backtestlab.data.ratelimit import Backoff, TokenBucket
from backtestlab.data.resampler import (
    RESAMPLED,
    SeriesLoader,
    cross_check_daily,
    cross_check_h4,
)
from backtestlab.data.store import ParquetStore, load_corporate_actions
from backtestlab.data.timeframes import (
    H1AnchorError,
    TimeframeConfig,
    load_h1,
    load_timeframe_config,
)
from backtestlab.data.timeutil import as_ist, now_ist
from backtestlab.data.universe import load_universe, sync_universe
from backtestlab.settings import Settings, get_settings

data_app = typer.Typer(help="Download, store and check market data.", no_args_is_help=True)
instruments_app = typer.Typer(help="Kite instrument master.", no_args_is_help=True)
universe_app = typer.Typer(help="Named symbol universes (NIFTY50, ...).", no_args_is_help=True)
data_app.add_typer(instruments_app, name="instruments")
data_app.add_typer(universe_app, name="universe")

DEFAULT_LOOKBACK: dict[Timeframe, timedelta] = {
    Timeframe.D1: timedelta(days=5 * 365),
    Timeframe.H1: timedelta(days=2 * 365),
}
FALLBACK_LOOKBACK = timedelta(days=60)


@dataclass
class Ctx:
    """Lazily-built data-layer objects for one command."""

    settings: Settings

    @cached_property
    def db(self) -> MetaDB:
        return MetaDB(self.settings.database_path)

    @cached_property
    def store(self) -> ParquetStore:
        return ParquetStore(self.settings.candles_dir, self.db)

    @cached_property
    def calendar(self) -> TradingCalendar:
        override = self.settings.data_dir / "nse_holidays.yaml"
        return load_calendar(override if override.exists() else None)

    @cached_property
    def tf_config(self) -> TimeframeConfig:
        override = self.settings.data_dir / "timeframes.yaml"
        return load_timeframe_config(override if override.exists() else None)

    @cached_property
    def loader(self) -> SeriesLoader:
        return SeriesLoader(self.store, self.calendar, self.tf_config)

    @cached_property
    def master(self) -> InstrumentMaster:
        return InstrumentMaster(self.db)

    @cached_property
    def kite(self) -> Any:
        from backtestlab.data.kite_auth import KiteAuth

        return KiteAuth.from_settings(self.settings).client()

    @cached_property
    def fetcher(self) -> KiteFetcher:
        return KiteFetcher.from_db(
            self.kite,
            self.db,
            limiter=TokenBucket(self.settings.kite_hist_rate),
            backoff=Backoff(retries=self.settings.kite_max_retries),
        )

    @cached_property
    def bulk(self) -> BulkFetcher:
        return BulkFetcher(self.fetcher, self.store, self.db)


def _ctx() -> Ctx:
    return Ctx(get_settings())


def _csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _timeframe(text: str) -> Timeframe:
    try:
        return Timeframe.parse(text)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--interval") from exc


def _exchange(text: str) -> Exchange:
    try:
        return Exchange(text.upper())
    except ValueError:
        raise typer.BadParameter(
            f"{text!r}; use one of {', '.join(e.value for e in Exchange)}", param_hint="--exchange"
        ) from None


def _run_tasks(ctx: Ctx, tasks: list[FetchTask], description: str) -> JobResult:
    if not tasks:
        typer.echo("Nothing to fetch: everything requested is already stored.")
        return JobResult("")
    job_id = ctx.bulk.create_job(tasks, description)
    typer.echo(f"Job {job_id}: {len(tasks)} task(s). Resume with `data fetch --resume {job_id}`.")
    return _run_job(ctx, job_id)


def _run_job(ctx: Ctx, job_id: str) -> JobResult:
    def progress(n: int, total: int, task: FetchTask, rows: int) -> None:
        typer.echo(
            f"  [{n}/{total}] {task.target.key} {task.timeframe.value} "
            f"{task.start:%Y-%m-%d}..{task.end:%Y-%m-%d}: {rows} bars"
        )

    result = ctx.bulk.run(job_id, progress=progress)
    color = typer.colors.GREEN if result.ok else typer.colors.YELLOW
    typer.secho(
        f"Done: {result.done} task(s) ok, {result.failed} failed, {result.rows} bars written.",
        fg=color,
    )
    for err in result.errors[:20]:
        typer.secho(f"  {err}", fg=typer.colors.RED, err=True)
    if not result.ok:
        typer.echo(f"Retry the failed tasks with `backtestlab data fetch --resume {job_id}`.")
    return result


# --------------------------------------------------------------------------- instruments


@instruments_app.command("sync")
@handle_errors
def instruments_sync(
    exchanges: Annotated[
        str, typer.Option("--exchanges", "-e", help="Comma-separated exchanges.")
    ] = ",".join(e.value for e in DEFAULT_EXCHANGES),
) -> None:
    """Download today's instrument master from Kite (expired contracts are kept)."""
    ctx = _ctx()
    counts = ctx.master.sync(ctx.kite, [_exchange(e) for e in _csv(exchanges)])
    for ex, n in counts.items():
        typer.echo(f"{ex.value}: {n} instruments")


@instruments_app.command("show")
@handle_errors
def instruments_show(
    symbol: Annotated[str, typer.Argument(help="Trading symbol, e.g. RELIANCE.")],
    exchange: Annotated[str, typer.Option("--exchange", "-x")] = "NSE",
) -> None:
    """Print one instrument from the master."""
    inst = _ctx().master.get(_exchange(exchange), symbol.upper(), current=False)
    typer.echo(inst.model_dump_json(indent=2))


# --------------------------------------------------------------------------- fetch / update


def _resolve(
    ctx: Ctx, symbols: list[str], universe: str | None, exchange: Exchange
) -> list[Instrument]:
    names = [s.upper() for s in symbols]
    if universe:
        names += load_universe(universe, ctx.settings.data_dir)
    if not names:
        raise typer.BadParameter("Give --symbols and/or --universe")
    found, missing = ctx.master.get_many(exchange, list(dict.fromkeys(names)))
    if missing:
        typer.secho(
            f"Skipping {len(missing)} symbol(s) not in the {exchange.value} master: "
            f"{', '.join(missing)}",
            fg=typer.colors.YELLOW,
            err=True,
        )
    if not found:
        synced = ctx.master.latest_as_of(exchange)
        hint = f" (master synced {synced})" if synced else ""
        fail(
            f"None of the symbols are in the {exchange.value} instrument master{hint}. "
            "Run `backtestlab data instruments sync`."
        )
    return found


@data_app.command("fetch")
@handle_errors
def fetch(
    symbols: Annotated[str | None, typer.Option(help="Comma-separated symbols.")] = None,
    universe: Annotated[str | None, typer.Option(help="Named universe, e.g. NIFTY50.")] = None,
    interval: Annotated[
        str, typer.Option(help="Kite interval or timeframe (day, 60minute, 5m)")
    ] = "day",
    from_: Annotated[
        str | None,
        typer.Option("--from", help="Start date (default: 5y for day, 2y for 60minute, else 60d)."),
    ] = None,
    to: Annotated[str | None, typer.Option(help="End date/time (default: now).")] = None,
    exchange: Annotated[str, typer.Option("--exchange", "-x")] = "NSE",
    continuous: Annotated[
        bool, typer.Option(help="Continuous futures: symbols are underlyings (NIFTY, RELIANCE).")
    ] = False,
    force: Annotated[bool, typer.Option(help="Refetch the whole range, even if stored.")] = False,
    resume: Annotated[str | None, typer.Option(help="Resume an earlier job by id.")] = None,
) -> None:
    """Fetch historical candles into the store (only what is missing, unless --force)."""
    ctx = _ctx()
    if resume:
        result = _run_job(ctx, resume)
        raise typer.Exit(0 if result.ok else 1)
    tf = _timeframe(interval)
    end = as_ist(to) if to else now_ist()
    start = as_ist(from_) if from_ else end - DEFAULT_LOOKBACK.get(tf, FALLBACK_LOOKBACK)
    if continuous:
        ex = Exchange.NFO if exchange.upper() == "NSE" else _exchange(exchange)
        names = [s.upper() for s in _csv(symbols)]
        if not names:
            raise typer.BadParameter("--continuous needs --symbols (underlyings)")
        instruments = [ctx.master.nearest_future(n, ex) for n in names]
    else:
        instruments = _resolve(ctx, _csv(symbols), universe, _exchange(exchange))
    tasks = build_tasks(ctx.store, instruments, tf, start, end, force=force, continuous=continuous)
    desc = f"fetch {tf.value} {start:%Y-%m-%d}..{end:%Y-%m-%d} x{len(instruments)}"
    result = _run_tasks(ctx, tasks, desc)
    raise typer.Exit(0 if result.ok else 1)


@data_app.command("update")
@handle_errors
def update(
    interval: Annotated[str | None, typer.Option(help="Only this timeframe.")] = None,
    symbols: Annotated[str | None, typer.Option(help="Only these symbols.")] = None,
) -> None:
    """Incremental update of every Kite series already stored, up to now."""
    ctx = _ctx()
    tf_filter = _timeframe(interval) if interval else None
    wanted = {s.upper() for s in _csv(symbols)}
    tasks: list[FetchTask] = []
    end = now_ist()
    for info in ctx.store.list_series(source="kite"):
        if tf_filter and info.timeframe is not tf_filter:
            continue
        inst = info.instrument
        if wanted and inst.tradingsymbol not in wanted and (inst.underlying or "") not in wanted:
            continue
        if info.last_ts is None:
            continue
        if info.continuous:
            contract = ctx.master.nearest_future(inst.underlying or "", inst.exchange)
            tasks += build_tasks(
                ctx.store, [contract], info.timeframe, info.last_ts, end, continuous=True
            )
        else:
            if inst.expiry is not None and inst.expiry < info.last_ts.date():
                continue  # expired contract: nothing new will ever arrive
            tasks += build_tasks(ctx.store, [inst], info.timeframe, info.last_ts, end)
    result = _run_tasks(ctx, tasks, f"update x{len(tasks)}")
    raise typer.Exit(0 if result.ok else 1)


@data_app.command("capture-options")
@handle_errors
def capture_options(
    underlying: Annotated[str, typer.Option(help="Underlying name, e.g. NIFTY, BANKNIFTY.")],
    expiries: Annotated[int, typer.Option(help="How many nearest expiries.")] = 1,
    interval: Annotated[str, typer.Option()] = "minute",
    min_strike: Annotated[float | None, typer.Option()] = None,
    max_strike: Annotated[float | None, typer.Option()] = None,
    from_: Annotated[str | None, typer.Option("--from", help="Default: today.")] = None,
    exchange: Annotated[str, typer.Option("--exchange", "-x")] = "NFO",
) -> None:
    """Capture today's candles for live option contracts (run daily after the close).

    Kite has no history for expired options, so schedule this every trading day, e.g. cron:
    ``30 16 * * 1-5  backtestlab data instruments sync -e NFO && backtestlab data
    capture-options --underlying NIFTY --expiries 2``.
    """
    ctx = _ctx()
    ex = _exchange(exchange)
    options = ctx.master.list(ex, segment=Segment.OPTIONS, underlying=underlying.upper())
    today = now_ist().date()
    live = sorted({o.expiry for o in options if o.expiry and o.expiry >= today})[:expiries]
    chosen = [
        o
        for o in options
        if o.expiry in live
        and o.strike is not None
        and (min_strike is None or o.strike >= min_strike)
        and (max_strike is None or o.strike <= max_strike)
    ]
    if not chosen:
        fail(f"No live {ex.value} options on {underlying}. Sync the NFO/BFO master first.")
    tf = _timeframe(interval)
    start = as_ist(from_) if from_ else as_ist(today)
    typer.echo(f"{len(chosen)} contracts, expiries {', '.join(str(d) for d in live)}")
    tasks = build_tasks(ctx.store, chosen, tf, start, now_ist())
    result = _run_tasks(ctx, tasks, f"capture-options {underlying} {tf.value}")
    raise typer.Exit(0 if result.ok else 1)


@data_app.command("jobs")
@handle_errors
def jobs(limit: Annotated[int, typer.Option()] = 20) -> None:
    """Recent fetch jobs and their progress."""
    ctx = _ctx()
    for j in BulkFetcher(None, ctx.store, ctx.db).jobs(limit):  # type: ignore[arg-type]
        typer.echo(
            f"{j['job_id']}  {j['status']:<11} {j['done'] or 0}/{j['tasks']} done, "
            f"{j['failed'] or 0} failed  {j['description']}"
        )


@data_app.command("limits")
@handle_errors
def limits(
    set_: Annotated[
        list[str] | None, typer.Option("--set", help="INTERVAL=DAYS, e.g. minute=60. Repeatable.")
    ] = None,
) -> None:
    """Show (or change) Kite's max days per historical request, by interval."""
    db = _ctx().db
    for item in set_ or []:
        name, _, value = item.partition("=")
        if not value.isdigit():
            raise typer.BadParameter(f"{item!r}; expected INTERVAL=DAYS", param_hint="--set")
        db.set_max_days(name.strip(), int(value))
    for interval, days in db.interval_limits().items():
        typer.echo(f"{interval:<10} {days} days")


# --------------------------------------------------------------------------- inspect


@data_app.command("ls")
@handle_errors
def list_stored(
    symbols: Annotated[str | None, typer.Option(help="Only these symbols.")] = None,
) -> None:
    """Stored series with their ranges."""
    wanted = {s.upper() for s in _csv(symbols)}
    rows = _ctx().store.list_series()
    for s in rows:
        if wanted and s.instrument.tradingsymbol not in wanted:
            continue
        rng = f"{s.first_ts:%Y-%m-%d %H:%M}..{s.last_ts:%Y-%m-%d %H:%M}" if s.first_ts else "-"
        typer.echo(
            f"{s.key:<28} {s.timeframe.value:<6} {s.rows:>8} bars  {rng}  "
            f"[{s.source}, {s.adjustment}]"
        )
    if not rows:
        typer.echo("Store is empty. Try `backtestlab data fetch --symbols RELIANCE`.")


@data_app.command("show")
@handle_errors
def show(
    symbol: Annotated[str, typer.Argument()],
    interval: Annotated[str, typer.Option()] = "day",
    exchange: Annotated[str, typer.Option("--exchange", "-x")] = "NSE",
    tail: Annotated[int, typer.Option()] = 10,
) -> None:
    """Print the last bars of a series: 1H/1D as stored, 4H/1W/1M resampled (and cached)."""
    from backtestlab.data.sources.store import StoreDataSource

    ctx = _ctx()
    key = f"{_exchange(exchange).value}:{symbol.upper()}"
    tf = _timeframe(interval)
    info = ctx.store.series_info(key, tf.base)
    if info is None or info.first_ts is None or info.last_ts is None:
        fail(f"No stored {tf.base.value} data for {key}")
    if tf in RESAMPLED:
        out = ctx.loader.load(info.instrument, tf)
        typer.echo(out.drop(columns="bar_start").tail(tail).to_string())
        typer.echo(f"({len(out)} bars, built from {tf.base.value})")
        return
    src = StoreDataSource(store=ctx.store)
    df = src.get_history(info.instrument, tf, info.first_ts, info.last_ts)
    typer.echo(df.tail(tail).to_string())
    typer.echo(f"({len(df)} bars)")


@data_app.command("sql")
@handle_errors
def sql(query: Annotated[str, typer.Argument(help="SQL over the `candles` view.")]) -> None:
    """Run a DuckDB query over all stored candles (view ``candles``)."""
    con = _ctx().store.duckdb()
    typer.echo(con.sql(query).df().to_string())


# --------------------------------------------------------------------------- quality


@data_app.command("check")
@handle_errors
def check(
    interval: Annotated[str | None, typer.Option(help="Only this timeframe.")] = None,
    symbols: Annotated[str | None, typer.Option(help="Only these symbols.")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show sample timestamps.")
    ] = False,
) -> None:
    """Data-quality report for stored series; saved to the data_quality table."""
    ctx = _ctx()
    calendar = ctx.calendar
    tf_filter = _timeframe(interval) if interval else None
    wanted = {s.upper() for s in _csv(symbols)}
    issues: list[QualityIssue] = []
    checked = 0
    for info in ctx.store.list_series():
        if tf_filter and info.timeframe is not tf_filter:
            continue
        if wanted and info.instrument.tradingsymbol not in wanted:
            continue
        df = ctx.store.read(info.instrument, info.timeframe)
        issues += check_series(df, info.instrument, info.timeframe, calendar)
        checked += 1
        if info.timeframe is Timeframe.H1:
            issues += _cross_checks(ctx, info.instrument, tf_filter)
    run_id = save_report(ctx.db, issues)
    if as_json:
        typer.echo(
            json.dumps([{**i.__dict__, "timeframe": i.timeframe.value} for i in issues], indent=2)
        )
        return
    for i in issues:
        color = typer.colors.RED if i.severity == "error" else typer.colors.YELLOW
        line = f"{i.key:<28} {i.timeframe.value:<6} {i.check:<20} {i.count:>6}"
        if verbose and i.sample:
            line += "  e.g. " + ", ".join(i.sample)
        typer.secho(line, fg=color)
    errors = sum(1 for i in issues if i.severity == "error")
    typer.echo(
        f"Checked {checked} series: {errors} error(s), {len(issues) - errors} warning(s). "
        f"Report id {run_id}."
    )
    if errors:
        raise typer.Exit(1)


def _cross_checks(
    ctx: Ctx, instrument: Instrument, tf_filter: Timeframe | None
) -> list[QualityIssue]:
    """1H anchoring, 4H vs its 1H bars, and 1D vs the day's 1H bars."""
    cal, cfg = ctx.calendar, ctx.tf_config
    try:
        h1 = load_h1(ctx.store, instrument, cfg, cal, last_bar="separate")
    except H1AnchorError as exc:
        return [QualityIssue(instrument.key, Timeframe.H1, "h1_anchoring", "error", 1, (str(exc),))]
    issues: list[QualityIssue] = []
    if tf_filter in (None, Timeframe.H1, Timeframe.H4):
        h4 = ctx.loader.load(instrument, Timeframe.H4)
        issues += cross_check_h4(instrument, h1, h4, cfg, cal)
    if tf_filter in (None, Timeframe.H1, Timeframe.D1) and ctx.store.files(
        instrument, Timeframe.D1
    ):
        d1 = ctx.store.read(instrument, Timeframe.D1)
        issues += cross_check_daily(instrument, h1, d1, cal)
    return issues


# --------------------------------------------------------------------------- import / adjust


@data_app.command("import")
@handle_errors
def import_file(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="CSV or Parquet")],
    symbol: Annotated[str, typer.Option(help="Trading symbol to store it under.")],
    interval: Annotated[str, typer.Option()] = "1min",
    exchange: Annotated[str, typer.Option("--exchange", "-x")] = "NFO",
    expiry: Annotated[str | None, typer.Option(help="For contracts not in the master.")] = None,
    strike: Annotated[float | None, typer.Option()] = None,
    option_type: Annotated[str | None, typer.Option(help="CE or PE")] = None,
    underlying: Annotated[str | None, typer.Option()] = None,
    lot_size: Annotated[int, typer.Option()] = 1,
    timezone: Annotated[str, typer.Option(help="Timezone of naive timestamps.")] = "Asia/Kolkata",
    adjustment: Annotated[str, typer.Option(help="raw | vendor | back_adjusted")] = "raw",
) -> None:
    """Import vendor candles (e.g. expired options) into the store."""
    from backtestlab.data.instruments import UnknownInstrumentError
    from backtestlab.data.sources.files import read_bar_file

    ctx = _ctx()
    ex = _exchange(exchange)
    try:
        inst = ctx.master.get(ex, symbol.upper(), current=False)
    except UnknownInstrumentError:
        seg = Segment.OPTIONS if option_type else Segment.FUTURES if expiry else Segment.EQUITY
        inst = Instrument(
            instrument_token=0,
            tradingsymbol=symbol.upper(),
            exchange=ex,
            segment=seg,
            lot_size=lot_size,
            expiry=date.fromisoformat(expiry) if expiry else None,
            strike=strike,
            option_type=OptionType(option_type.upper()) if option_type else None,
            underlying=underlying.upper() if underlying else None,
        )
    if adjustment not in ("raw", "vendor", "back_adjusted"):
        raise typer.BadParameter("raw, vendor or back_adjusted", param_hint="--adjustment")
    df = read_bar_file(path, timezone=timezone)
    n = ctx.store.write(inst, _timeframe(interval), df, source="import", adjustment=adjustment)  # type: ignore[arg-type]
    typer.echo(f"Imported {n} bars into {inst.key} {_timeframe(interval).value}.")


@data_app.command("adjust")
@handle_errors
def adjust(
    actions: Annotated[
        Path, typer.Argument(exists=True, help="CSV: exchange,symbol,ex_date,action,ratio")
    ],
    interval: Annotated[str | None, typer.Option(help="Only this timeframe.")] = None,
) -> None:
    """Back-adjust stored equity series for splits/bonuses (each action applied once).

    Kite's own candles are normally already adjusted by Zerodha; use this for raw series
    (imports) or after confirming a split is not reflected in the stored data.
    """
    ctx = _ctx()
    cas = load_corporate_actions(actions)
    keys = {ca.key for ca in cas}
    tf_filter = _timeframe(interval) if interval else None
    for info in ctx.store.list_series():
        if info.key not in keys or (tf_filter and info.timeframe is not tf_filter):
            continue
        applied = ctx.store.apply_corporate_actions(info.instrument, info.timeframe, cas)
        for ca in applied:
            typer.echo(
                f"{info.key} {info.timeframe.value}: applied {ca.action} {ca.ratio} "
                f"(ex {ca.ex_date})"
            )


# --------------------------------------------------------------------------- universes


@universe_app.command("show")
@handle_errors
def universe_show(name: Annotated[str, typer.Argument()] = "NIFTY50") -> None:
    """List a universe's symbols."""
    syms = load_universe(name, get_settings().data_dir)
    typer.echo("\n".join(syms))
    typer.echo(f"({len(syms)} symbols)")


@universe_app.command("sync")
@handle_errors
def universe_sync(name: Annotated[str, typer.Argument()] = "NIFTY50") -> None:
    """Download current index constituents from NSE into DATA_DIR/universes."""
    path, n = sync_universe(name, get_settings().data_dir)
    typer.echo(f"Saved {n} symbols to {path}")


__all__ = ["data_app"]
