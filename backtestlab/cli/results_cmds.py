"""``backtestlab results ...``: stored runs, trades, success-rate leaderboards, exports and
tearsheets. ``backtestlab backtest run`` saves every run here unless given ``--no-save``."""

from __future__ import annotations

import json
import traceback
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any

import pandas as pd
import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import _csv, _ctx
from backtestlab.cli.strategy_cmds import _sets
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.timeutil import now_ist

results_app = typer.Typer(
    help="Stored backtest runs: trades, success rates, leaderboards, exports, tearsheets.",
    no_args_is_help=True,
)


def _store() -> Any:
    from backtestlab.results.store import ResultStore

    return ResultStore.open(_ctx().settings.results_url)


# --------------------------------------------------------------------------- saving runs


@dataclass
class RunRecorder:
    """Records one ``backtest run``: a RUNNING row before the engine starts, then trades,
    metrics, equity and benchmarks (or the error) after."""

    ctx: Any
    store: Any
    run_id: str
    data: list[Any]
    primary: Timeframe
    start: str
    end: str
    initial_capital: float

    @classmethod
    def begin(
        cls,
        ctx: Any,
        strategy: Any,
        ecfg: Any,
        spec: Any,
        plan: Any,
        data: list[Any],
        *,
        universe: str | None,
        start: datetime | None,
        end: datetime | None,
        label: str = "",
    ) -> RunRecorder:
        from backtestlab.results.store import RunMeta

        store = _store()
        first, last, snapshot = None, None, {}
        for inst, frames in data:
            for tf, frame in frames.items():
                if len(frame) == 0:
                    continue
                lo, hi = frame.index[0], frame.index[-1]
                snapshot[f"{inst.key}@{tf.value}"] = {
                    "first": lo.isoformat(),
                    "last": hi.isoformat(),
                    "rows": len(frame),
                }
                if tf == plan.primary:
                    first = lo if first is None or lo < first else first
                    last = hi if last is None or hi > last else last
        s = start.date() if start else (first.date() if first is not None else now_ist().date())
        e = end.date() if end else (last.date() if last is not None else s)
        segment = (
            data[0][0].segment.value
            if spec.type == "same"
            else ("FUTURES" if spec.type == "future" else "OPTIONS")
        )
        n = len(data)
        capital = ecfg.initial_capital * (n if ecfg.mode == "isolated" and n > 1 else 1)
        meta = RunMeta(
            strategy=strategy,
            timeframe=plan.primary.value,
            timeframes=[t.value for t in plan.all],
            start=s.isoformat(),
            end=e.isoformat(),
            initial_capital=capital,
            segment=segment,
            execution=spec.describe(),
            universe={"name": universe, "symbols": [inst.tradingsymbol for inst, _ in data]},
            cost_profile=ecfg.model_dump(
                mode="json", exclude={"workers", "outcome_classifier", "outcome_params"}
            ),
            outcome_classifier=ecfg.outcome_classifier,
            outcome_params=dict(ecfg.outcome_params),
            data_snapshot=snapshot,
            label=label,
        )
        run_id = store.start_run(meta)
        return cls(ctx, store, run_id, data, plan.primary, meta.start, meta.end, capital)

    def fail(self, exc: BaseException) -> None:
        msg = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        self.store.fail_run(self.run_id, msg)

    def finish(self, result: Any, benchmark: str | None) -> str:
        from backtestlab.results.metrics import equity_stats

        classify = self._classifier()
        total = equity_stats(result.equity, self.initial_capital)["total_return_pct"]
        extra, notes = self._benchmarks(benchmark, total)
        self.store.finish_run(
            self.run_id,
            result.trades,
            result.equity,
            classify=classify,
            extra_metrics=extra,
            notes=[*result.notes, *notes],
        )
        result.notes.extend(notes)  # shown with the run's other notes
        return str(self.run_id)

    def _classifier(self) -> Any:
        from backtestlab.data.sector_map import SectorMap

        try:
            sm = SectorMap(self.ctx.db)
            sm.ensure_seeded()
            table = sm.classify_all(date.fromisoformat(self.end))
        except Exception:
            table = {}

        def classify(symbol: str) -> tuple[str | None, str | None]:
            c = table.get(symbol.upper())
            return (c.industry, c.sector) if c else (None, None)

        return classify

    def _benchmarks(
        self, override: str | None, total: float | None
    ) -> tuple[dict[str, Any], list[str]]:
        from backtestlab.data.sector_map import SectorMap
        from backtestlab.results.benchmarks import benchmark_metrics, choose_index, index_key

        notes: list[str] = []
        closes = {
            inst.key: frames[self.primary]["close"]
            for inst, frames in self.data
            if self.primary in frames
        }
        name = override
        if name is None:
            sm = SectorMap(self.ctx.db)

            def members(idx: str) -> list[str] | None:
                m = sm.members(idx, date.fromisoformat(self.end))
                return m.symbols if m else None

            try:
                name = choose_index([inst.tradingsymbol for inst, _ in self.data], members)
            except Exception:
                name = "NIFTY 50"
        key = index_key(name)
        index_closes = None
        info = self.ctx.store.series_info(key, Timeframe.D1)
        if info is None:
            notes.append(
                f"benchmark {name}: no stored daily bars for {key}; fetch them with "
                f'`backtestlab data fetch --symbols "{key.split(":", 1)[1]}" --interval day`'
            )
        else:
            frame = self.ctx.loader.load(info.instrument, Timeframe.D1, None, None)
            index_closes = frame["close"] if frame is not None and len(frame) else None
        extra = benchmark_metrics(
            closes, name, index_closes, self.start, self.end, strategy_return_pct=total
        )
        return extra, notes


# --------------------------------------------------------------------------- helpers


def _tf(text: str | None) -> str | None:
    if not text:
        return None
    try:
        return Timeframe.parse(text).value
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--tf") from exc


def _list(text: str | None) -> list[str] | None:
    vals = _csv(text)
    return vals or None


def _filters(
    strategy: str | None,
    symbol: str | None,
    industry: str | None,
    sector: str | None,
    segment: str | None,
    tf: str | None,
    year: str | None,
    pattern: str | None,
    since: str | None,
    until: str | None,
) -> dict[str, Any]:
    return {
        "strategy": _list(strategy),
        "symbol": [s.upper() for s in _csv(symbol)] or None,
        "industry": _list(industry),
        "sector": _list(sector),
        "segment": [s.upper() for s in _csv(segment)] or None,
        "timeframe": [_tf(t) for t in _csv(tf)] or None,
        "year": [int(y) for y in _csv(year)] or None,
        "pattern": _list(pattern),
        "since": since,
        "until": until,
    }


def _cell(v: Any, digits: int = 2) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "-"
    if isinstance(v, float):
        return f"{v:,.{digits}f}"
    return str(v)


def _print_table(
    df: pd.DataFrame, columns: list[tuple[str, str]], limit: int | None = None
) -> None:
    """``columns``: (column, header) pairs. Left-aligns text, right-aligns numbers."""
    rows = df.head(limit) if limit else df
    cells = [[_cell(r[c]) for c, _ in columns] for _, r in rows.iterrows()]
    widths = [max([len(h), *(len(row[k]) for row in cells)]) for k, (_, h) in enumerate(columns)]
    numeric = [pd.api.types.is_numeric_dtype(df[c]) for c, _ in columns]
    head = "  ".join(
        h.rjust(w) if num else h.ljust(w)
        for (_, h), w, num in zip(columns, widths, numeric, strict=True)
    )
    typer.secho(head, bold=True)
    for row in cells:
        typer.echo(
            "  ".join(
                v.rjust(w) if num else v.ljust(w)
                for v, w, num in zip(row, widths, numeric, strict=True)
            )
        )
    if limit and len(df) > limit:
        typer.echo(f"... {len(df) - limit} more rows")


StrategyOpt = Annotated[
    str | None, typer.Option("--strategy", "-s", help="Strategy name(s), comma-separated.")
]
SymbolOpt = Annotated[str | None, typer.Option("--symbol", help="Signal symbol(s).")]
IndustryOpt = Annotated[str | None, typer.Option("--industry", help="Industry name(s).")]
SectorOpt = Annotated[str | None, typer.Option("--sector", help="Sector name(s).")]
SegmentOpt = Annotated[str | None, typer.Option("--segment", help="EQUITY | FUTURES | OPTIONS.")]
TfOpt = Annotated[str | None, typer.Option("--tf", help="Timeframe(s), e.g. 4H,1D.")]
YearOpt = Annotated[str | None, typer.Option("--year", help="Exit year(s).")]
PatternOpt = Annotated[str | None, typer.Option("--pattern", help="Signal pattern(s).")]
SinceOpt = Annotated[str | None, typer.Option("--since", help="Exit on/after YYYY-MM-DD.")]
UntilOpt = Annotated[str | None, typer.Option("--until", help="Exit on/before YYYY-MM-DD.")]
AllRunsOpt = Annotated[
    bool,
    typer.Option("--all-runs", help="Count every run (default: newest run per strategy + config)."),
]


# --------------------------------------------------------------------------- commands


@results_app.command("runs")
@handle_errors
def runs(
    strategy: StrategyOpt = None,
    status: Annotated[str | None, typer.Option(help="RUNNING | COMPLETED | FAILED.")] = None,
    limit: Annotated[int, typer.Option(help="Most recent N runs.")] = 30,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List stored runs, newest first."""
    store = _store()
    df = store.runs(strategy=strategy, status=status, limit=limit)
    if as_json:
        typer.echo(df.to_json(orient="records", date_format="iso", indent=2))
        return
    if df.empty:
        typer.echo("No runs stored yet; `backtestlab backtest run ...` saves one.")
        return
    df = df.assign(
        started=pd.to_datetime(df["started_at"]).dt.strftime("%Y-%m-%d %H:%M"),
        symbols=[len((u or {}).get("symbols") or []) for u in df["universe"]],
        dates=df["start_date"] + " .. " + df["end_date"],
    )
    _print_table(
        df,
        [
            ("id", "run"),
            ("started", "started (UTC)"),
            ("strategy", "strategy"),
            ("timeframe", "tf"),
            ("segment", "segment"),
            ("symbols", "symbols"),
            ("dates", "dates"),
            ("trades", "trades"),
            ("outcome_classifier", "outcome rule"),
            ("status", "status"),
            ("label", "label"),
        ],
    )


@results_app.command("show")
@handle_errors
def show(
    run_id: Annotated[str, typer.Argument(help="Run id (or a unique prefix).")],
    by: Annotated[
        str | None,
        typer.Option(
            help="Also break down by: symbol | industry | sector | segment | timeframe | year."
        ),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """A run's identity and metrics (success rate with 95% Wilson interval, P&L, risk)."""
    store = _store()
    run = store.run(run_id)
    o = store.overall(run["id"])
    if as_json:
        out = {"run": run, "metrics": o}
        if by:
            out["by"] = store.metrics(run["id"], by).to_dict(orient="records")
        typer.echo(json.dumps(out, indent=2, default=str))
        return
    typer.secho(
        f"Run {run['id']}  {run['strategy']} v{run['strategy_version']}  {run['timeframe']}  "
        f"[{run['status']}]",
        bold=True,
    )
    syms = (run["universe"] or {}).get("symbols") or []
    typer.echo(
        f"  {run['start_date']} .. {run['end_date']}  {run['segment']} ({run['execution']})  "
        f"{len(syms)} symbol(s): {', '.join(syms[:8])}{' ...' if len(syms) > 8 else ''}"
    )
    typer.echo(
        f"  params {json.dumps(run['params'])}  outcome rule {run['outcome_classifier']} "
        f"{json.dumps(run['outcome_params'])}"
    )
    typer.echo(f"  git {run['git_commit'] or '-'}  config {run['config_hash'][:16]}")
    if run["error"]:
        typer.secho(f"  error: {run['error']}", fg=typer.colors.RED)
    if not o:
        return
    _print_success(o)
    lines = [
        ("Trades", "trades", 0),
        ("Wins / losses", None, 0),
        ("Avg win / avg loss", None, 2),
        ("Payoff ratio", "payoff_ratio", 2),
        ("Profit factor", "profit_factor", 2),
        ("Expectancy (Rs)", "expectancy", 2),
        ("Expectancy (R)", "expectancy_r", 3),
        ("Net P&L", "net_pnl", 2),
        ("Costs", "costs", 2),
        ("Total return %", "total_return_pct", 2),
        ("CAGR %", "cagr_pct", 2),
        ("Max drawdown %", "max_drawdown_pct", 2),
        ("Sharpe / Sortino / Calmar", None, 2),
        ("Exposure %", "exposure_pct", 1),
        ("Avg bars held", "avg_bars_held", 1),
        ("Longest win / loss streak", None, 0),
        ("Best / worst trade", None, 2),
    ]
    pairs = {
        "Wins / losses": ("wins", "losses"),
        "Avg win / avg loss": ("avg_win", "avg_loss"),
        "Longest win / loss streak": ("longest_win_streak", "longest_loss_streak"),
        "Best / worst trade": ("best_trade", "worst_trade"),
    }
    for label, key, d in lines:
        if key is None and label in pairs:
            a, b = pairs[label]
            val = f"{_num(o.get(a), d)} / {_num(o.get(b), d)}"
        elif key is None:
            val = " / ".join(_num(o.get(k), d) for k in ("sharpe", "sortino", "calmar"))
        else:
            val = _num(o.get(key), d)
        typer.echo(f"  {label:<27}{val}")
    typer.secho("  Benchmarks", bold=True)
    typer.echo(
        f"  {'Buy & hold (symbols) %':<27}{_num(o.get('benchmark_bh_return_pct'), 2)}"
        f"   excess {_num(o.get('benchmark_excess_vs_bh_pct'), 2)} pp"
    )
    typer.echo(
        f"  {('Index ' + str(o.get('benchmark_index') or '-') + ' %'):<27}"
        f"{_num(o.get('benchmark_index_return_pct'), 2)}"
        f"   excess {_num(o.get('benchmark_excess_vs_index_pct'), 2)} pp"
    )
    if by:
        df = store.metrics(run["id"], by)
        if df.empty:
            typer.echo(f"  (no {by} breakdown)")
            return
        wide = df.pivot_table(
            index="scope_key", columns="metric", values="value", aggfunc="first"
        ).reset_index()
        typer.secho(f"\n  By {by}", bold=True)
        _print_board(wide.rename(columns={"scope_key": by}), [by])


def _num(v: Any, digits: int) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "-"
    if isinstance(v, str):
        return v
    return f"{float(v):,.{digits}f}"


def _print_success(o: dict[str, Any]) -> None:
    sr = o.get("success_rate")
    lo, hi = o.get("success_rate_low"), o.get("success_rate_high")
    conf = o.get("confidence") or ""
    color = typer.colors.YELLOW if conf != "ok" else typer.colors.GREEN
    typer.secho(
        f"  SUCCESS RATE {_num(sr, 2)}%  (95% CI {_num(lo, 1)}-{_num(hi, 1)}%)  "
        f"{_num(o.get('successes'), 0)} success / {_num(o.get('failures'), 0)} failure / "
        f"{_num(o.get('breakevens'), 0)} breakeven  [{conf}]",
        fg=color,
        bold=True,
    )


def _print_board(board: pd.DataFrame, keys: list[str], limit: int | None = None) -> None:
    b = board.copy()
    for c in ("success_rate_low", "success_rate_high", "success_rate"):
        if c not in b:
            b[c] = None
    b["ci"] = [
        "-" if pd.isna(lo) else f"{lo:.0f}-{hi:.0f}"
        for lo, hi in zip(
            pd.to_numeric(b["success_rate_low"]), pd.to_numeric(b["success_rate_high"]), strict=True
        )
    ]
    cols = [(k, k) for k in keys] + [
        ("trades", "trades"),
        ("success_rate", "success%"),
        ("ci", "95% CI"),
        ("breakevens", "BE"),
        ("expectancy", "exp Rs"),
        ("expectancy_r", "exp R"),
        ("profit_factor", "PF"),
        ("payoff_ratio", "payoff"),
        ("net_pnl", "net P&L"),
        ("confidence", "confidence"),
    ]
    cols = [(c, h) for c, h in cols if c in b.columns]
    for c, _ in cols:
        if c not in keys and c not in ("ci", "confidence"):
            b[c] = pd.to_numeric(b[c], errors="coerce")
    _print_table(b, cols, limit)


@results_app.command("trades")
@handle_errors
def trades(
    run: Annotated[str | None, typer.Option("--run", "-r", help="Only this run.")] = None,
    strategy: StrategyOpt = None,
    symbol: SymbolOpt = None,
    industry: IndustryOpt = None,
    sector: SectorOpt = None,
    segment: SegmentOpt = None,
    tf: TfOpt = None,
    year: YearOpt = None,
    pattern: PatternOpt = None,
    since: SinceOpt = None,
    until: UntilOpt = None,
    outcome: Annotated[
        str | None, typer.Option(help="SUCCESS | FAILURE | BREAKEVEN (comma-separated).")
    ] = None,
    exit_reason: Annotated[str | None, typer.Option(help="Exit reason(s).")] = None,
    all_runs: AllRunsOpt = False,
    limit: Annotated[int, typer.Option(help="Rows to print (0: all).")] = 30,
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Write the selection to .csv or .xlsx.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Query stored trades with their outcome (every filter is optional)."""
    from backtestlab.results.export import export_trades

    store = _store()
    f = _filters(strategy, symbol, industry, sector, segment, tf, year, pattern, since, until)
    f["outcome"] = [o.upper() for o in _csv(outcome)] or None
    f["exit_reason"] = [e.upper() for e in _csv(exit_reason)] or None
    df = store.trades([run] if run else None, latest_only=not all_runs and not run, **f)
    if out is not None:
        export_trades(df, out)
        typer.echo(f"{len(df)} trades written to {out}")
        return
    if as_json:
        typer.echo(df.to_json(orient="records", date_format="iso", indent=2))
        return
    if df.empty:
        typer.echo("No matching trades.")
        return
    view = df.assign(
        entry=df["entry_time"].dt.strftime("%Y-%m-%d %H:%M"),
        exit=df["exit_time"].dt.strftime("%Y-%m-%d %H:%M"),
    )
    _print_table(
        view.iloc[::-1],
        [
            ("run_id", "run"),
            ("strategy", "strategy"),
            ("symbol", "symbol"),
            ("industry", "industry"),
            ("timeframe", "tf"),
            ("side", "side"),
            ("entry", "entry"),
            ("exit", "exit"),
            ("net_pnl", "net P&L"),
            ("return_pct", "ret %"),
            ("r_multiple", "R"),
            ("bars_held", "bars"),
            ("exit_reason", "exit"),
            ("outcome", "outcome"),
            ("pattern", "pattern"),
        ],
        limit or None,
    )
    typer.echo(f"{len(df)} trades")


@results_app.command("leaderboard")
@handle_errors
def leaderboard_cmd(
    group_by: Annotated[
        str,
        typer.Option(
            "--group-by",
            "-g",
            help="Columns after strategy: industry, sector, timeframe, segment, year, symbol, "
            "pattern, side, exit_reason.",
        ),
    ] = "industry,timeframe",
    sort: Annotated[
        str,
        typer.Option(
            help="success_rate | success_rate_low | expectancy | expectancy_r | profit_factor | "
            "net_pnl."
        ),
    ] = "success_rate",
    min_trades: Annotated[int, typer.Option(help="Hide groups with fewer trades.")] = 0,
    confidence_trades: Annotated[
        int, typer.Option(help="Below this many decided trades: 'low confidence'.")
    ] = 30,
    top: Annotated[int, typer.Option(help="Rows to show (0: all).")] = 50,
    strategy: StrategyOpt = None,
    symbol: SymbolOpt = None,
    industry: IndustryOpt = None,
    sector: SectorOpt = None,
    segment: SegmentOpt = None,
    tf: TfOpt = None,
    year: YearOpt = None,
    pattern: PatternOpt = None,
    since: SinceOpt = None,
    until: UntilOpt = None,
    all_runs: AllRunsOpt = False,
    as_matrix: Annotated[
        bool, typer.Option("--matrix", help="Strategy x group matrix instead of a ranked list.")
    ] = False,
    value: Annotated[
        str, typer.Option(help="--matrix cell: success_rate | expectancy | expectancy_r | trades.")
    ] = "success_rate",
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Write to .csv or .xlsx.")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Success rate and key metrics by strategy x group, best first.

    Example: ``backtestlab results leaderboard --group-by industry,timeframe --industry
    Healthcare --tf 4H`` answers "which strategy works best on Healthcare on 4H?".
    """
    from backtestlab.results.leaderboard import leaderboard, matrix

    store = _store()
    keys = [g for g in _csv(group_by) if g != "strategy"]
    f = _filters(strategy, symbol, industry, sector, segment, tf, year, pattern, since, until)
    df = store.trades(latest_only=not all_runs, **f)
    if as_matrix:
        if not keys:
            fail("--matrix needs at least one --group-by column")
        board = matrix(df, keys, value=value, min_trades=min_trades)
    else:
        board = leaderboard(
            df,
            keys,
            sort_by=sort,
            min_trades=min_trades,
            confidence_trades=confidence_trades,
            top=top or None,
        )
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.suffix.lower() == ".xlsx":
            board.to_excel(out, index=as_matrix)
        else:
            board.to_csv(out, index=as_matrix)
        typer.echo(f"Leaderboard written to {out}")
        return
    if as_json:
        typer.echo(
            board.reset_index().to_json(orient="records", indent=2)
            if as_matrix
            else board.to_json(orient="records", indent=2)
        )
        return
    if board.empty:
        typer.echo("No trades match; run some backtests first (`backtestlab backtest run ...`).")
        return
    n_runs = df["run_id"].nunique()
    typer.secho(
        f"{len(df)} trades from {n_runs} run(s)"
        f"{'' if all_runs else ' (newest run per strategy + config)'}; success rate = "
        "successes / (successes + failures), breakevens (BE) shown apart",
        fg=typer.colors.BRIGHT_BLACK,
    )
    if as_matrix:
        m = board.reset_index()
        for c in m.columns[1:]:
            m[c] = pd.to_numeric(m[c], errors="coerce")
        _print_table(m, [(c, str(c)) for c in m.columns])
        return
    _print_board(board, ["strategy", *keys])


@results_app.command("export")
@handle_errors
def export(
    run_id: Annotated[str, typer.Argument(help="Run id (or a unique prefix).")],
    fmt: Annotated[str, typer.Option("--format", "-f", help="csv | xlsx.")] = "csv",
    out: Annotated[Path, typer.Option("--out", "-o", help="Output folder.")] = Path("exports"),
) -> None:
    """Write a run's trades, metrics (every scope) and equity curve to CSV files or a
    workbook."""
    from backtestlab.results.export import export_run

    for p in export_run(_store(), run_id, out, fmt.lower()):
        typer.echo(f"Wrote {p}")


@results_app.command("tearsheet")
@handle_errors
def tearsheet(
    run_id: Annotated[str, typer.Argument(help="Run id (or a unique prefix).")],
    out: Annotated[Path | None, typer.Option("--out", "-o", help="HTML file.")] = None,
    open_it: Annotated[bool, typer.Option("--open", help="Open it in the browser.")] = False,
) -> None:
    """HTML tearsheet: headline metrics, success rate + CI, equity, drawdown, benchmarks,
    breakdowns and trades."""
    from backtestlab.results.tearsheet import write_tearsheet

    store = _store()
    rid = store.resolve(run_id)
    path = write_tearsheet(store, rid, out or Path("tearsheets") / f"{rid}.html")
    typer.echo(f"Tearsheet written to {path}")
    if open_it:
        import webbrowser

        webbrowser.open(path.resolve().as_uri())


@results_app.command("reclassify")
@handle_errors
def reclassify(
    run_id: Annotated[str, typer.Argument(help="Run id (or a unique prefix).")],
    outcome: Annotated[
        str, typer.Option(help="net_pnl | exit_reason | r_multiple | return_within | return_pct.")
    ],
    outcome_set: Annotated[
        list[str] | None, typer.Option("--outcome-set", help="Classifier param KEY=VALUE.")
    ] = None,
) -> None:
    """Re-judge a stored run's trades with another outcome rule and recompute its metrics."""
    from backtestlab.core import registry

    try:
        counts = _store().reclassify(run_id, outcome, _sets(outcome_set))
    except registry.RegistryError as exc:
        fail(str(exc))
    typer.echo(
        "Reclassified: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no trades"
    )


@results_app.command("delete")
@handle_errors
def delete(
    run_id: Annotated[str, typer.Argument(help="Run id (or a unique prefix).")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
) -> None:
    """Delete a run with its trades, metrics and equity curve."""
    store = _store()
    rid = store.resolve(run_id)
    if not yes:
        typer.confirm(f"Delete run {rid} and all its trades?", abort=True)
    store.delete_run(rid)
    typer.echo(f"Deleted run {rid}")


@results_app.command("sync-patterns")
@handle_errors
def sync_patterns(
    tf: TfOpt = None,
    pattern: PatternOpt = None,
) -> None:
    """Copy detected patterns and their outcomes from the pattern store (``patterns scan``)
    into the results database's pattern_events / pattern_outcomes tables."""
    from backtestlab.patterns.stats import PatternStore

    records = PatternStore(_ctx().db).query(patterns=_csv(pattern), timeframe=_tf(tf))
    events, outcomes = _store().sync_patterns(records)
    typer.echo(f"Synced {events} pattern events and {outcomes} outcomes")


@results_app.command("db")
@handle_errors
def db_info() -> None:
    """Show the results database URL and its schema revision (migrating it if needed)."""
    from backtestlab.results.db import current_revision, head_revision

    url = _ctx().settings.results_url
    store = _store()
    typer.echo(f"url       {url}")
    typer.echo(f"revision  {current_revision(store.engine)} (head {head_revision()})")
