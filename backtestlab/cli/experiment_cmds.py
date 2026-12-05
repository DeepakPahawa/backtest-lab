"""``backtestlab experiment ...``: batch experiments, optimisation and robustness checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import pandas as pd
import typer

from backtestlab.cli.common import fail, handle_errors
from backtestlab.cli.data_cmds import _csv, _ctx

experiment_app = typer.Typer(
    help="Run strategy x universe x timeframe x param-grid experiments with IS/OOS, "
    "walk-forward and Monte Carlo robustness checks.",
    no_args_is_help=True,
)

FLAG_TAGS = {
    "no_trades": "NOTRADES",
    "no_eligible_params": "NOOPT",
    "low_sample_is": "LOWN-IS",
    "low_sample_oos": "LOWN-OOS",
    "no_edge": "NOEDGE",
    "oos_success_drop": "DROP",
    "oos_edge_lost": "EDGE-LOST",
    "wfa_low_efficiency": "WFE",
    "wfa_inconsistent": "WF-INCONS",
    "unstable_params": "SPIKE",
    "mc_drawdown_risk": "MC-DD",
}
FLAG_LEGEND = (
    "LOWN-IS/LOWN-OOS few trades; DROP OOS success rate fell sharply vs IS; EDGE-LOST OOS edge "
    "gone; WFE low walk-forward efficiency; WF-INCONS inconsistent windows; SPIKE unstable "
    "params; MC-DD high Monte Carlo drawdown; NOOPT no param set had enough trades; NOEDGE best IS "
    "params already lose money"
)
VERDICT_COLOR = {
    "ROBUST": typer.colors.GREEN,
    "CAUTION": typer.colors.YELLOW,
    "LOW SAMPLE": typer.colors.YELLOW,
    "OVERFIT": typer.colors.RED,
    "NO TRADES": typer.colors.BRIGHT_BLACK,
    "NO DATA": typer.colors.BRIGHT_BLACK,
    "ERROR": typer.colors.RED,
}


def _store() -> Any:
    from backtestlab.cli.results_cmds import _store as results_store
    from backtestlab.experiments.store import ExperimentStore

    return ExperimentStore(results_store().engine)


def _load_spec(path: Path) -> Any:
    from backtestlab.experiments.spec import ExperimentSpec

    if not path.exists():
        fail(f"{path} not found")
    return ExperimentSpec.load(path)


def _plan(spec: Any) -> Any:
    from backtestlab.data.sector_map import SectorMap
    from backtestlab.experiments.plan import build_plan

    c = _ctx()
    return build_plan(spec, SectorMap(c.db), c.settings.data_dir)


# --------------------------------------------------------------------------- formatting


def _n(v: Any, digits: int = 1, suffix: str = "") -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "-"
    return f"{v:,.{digits}f}{suffix}"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    s = int(seconds)
    if s < 90:
        return f"{s}s"
    if s < 5400:
        return f"{s // 60}m"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def board_table(df: pd.DataFrame) -> pd.DataFrame:
    """Pre-formatted columns for printing."""
    out = pd.DataFrame(
        {
            "#": range(1, len(df) + 1),
            "strategy": df["strategy"],
            "universe": df["universe"].str.slice(0, 24),
            "tf": df["timeframe"],
            "params": df["params"].str.slice(0, 30),
            "IS n": df["is_trades"].map(lambda v: _n(v, 0)),
            "IS succ%": df["is_success_rate"].map(_n),
            "IS exp": df["is_expectancy"].map(lambda v: _n(v, 0)),
            "OOS n": df["oos_trades"].map(lambda v: _n(v, 0)),
            "OOS succ%": df["oos_success_rate"].map(_n),
            "OOS exp": df["oos_expectancy"].map(lambda v: _n(v, 0)),
            "OOS PF": df["oos_profit_factor"].map(lambda v: _n(v, 2)),
            "drop": df["success_drop"].map(lambda v: _n(v, 1)),
            "WFE": df["wfa_efficiency"].map(lambda v: _n(v, 2)),
            "verdict": df["verdict"],
            "warnings": df["flags"].map(
                lambda fl: " ".join(FLAG_TAGS.get(f, f) for f in fl) or "-"
            ),
        }
    )
    return out


def print_board(df: pd.DataFrame, limit: int | None = None) -> None:
    if df.empty:
        typer.echo("No finished jobs with results yet.")
        return
    shown = board_table(df.head(limit) if limit else df)
    widths = {c: max(len(c), *(len(str(v)) for v in shown[c])) for c in shown.columns}
    numeric = {
        "#",
        "IS n",
        "IS succ%",
        "IS exp",
        "OOS n",
        "OOS succ%",
        "OOS exp",
        "OOS PF",
        "drop",
        "WFE",
    }

    def line(vals: dict[str, str]) -> str:
        return "  ".join(
            vals[c].rjust(widths[c]) if c in numeric else vals[c].ljust(widths[c])
            for c in shown.columns
        )

    typer.secho(line({c: c for c in shown.columns}), bold=True)
    for _, r in shown.iterrows():
        text = line({c: str(r[c]) for c in shown.columns})
        typer.secho(text, fg=VERDICT_COLOR.get(r["verdict"]))
    if limit and len(df) > limit:
        typer.echo(f"... {len(df) - limit} more rows (--top 0 shows all)")
    typer.secho(f"\nWarnings: {FLAG_LEGEND}.", fg=typer.colors.BRIGHT_BLACK)
    typer.secho(
        "IS = in-sample (params chosen here), OOS = out-of-sample (never used to choose); "
        "ranked by OOS.",
        fg=typer.colors.BRIGHT_BLACK,
    )


# --------------------------------------------------------------------------- run


@experiment_app.command("run")
@handle_errors
def run(
    spec_file: Annotated[Path, typer.Argument(help="Experiment spec YAML.", metavar="SPEC")],
    workers: Annotated[
        int, typer.Option("--jobs", "-j", min=1, help="Jobs to run in parallel processes.")
    ] = 1,
    force: Annotated[
        bool, typer.Option("--force", help="Recompute everything; ignore finished jobs and cache.")
    ] = False,
    fresh: Annotated[
        bool, typer.Option("--fresh", help="Forget this experiment's progress (cache still used).")
    ] = False,
    no_retry: Annotated[
        bool, typer.Option("--no-retry", help="Do not re-run jobs that failed last time.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the job matrix and stop.")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show steps within a job.")
    ] = False,
    top: Annotated[int, typer.Option(help="Leaderboard rows to print (0: all).")] = 25,
    sort: Annotated[str, typer.Option(help="Leaderboard sort key.")] = "oos_objective",
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Also write the leaderboard (.csv/.xlsx).")
    ] = None,
) -> None:
    """Run a full experiment matrix and print the IS-vs-OOS leaderboard.

    Running the same spec again resumes it: finished jobs stay, interrupted / failed ones run
    again, and jobs whose config hash was already computed are skipped.

    Example: ``backtestlab experiment run examples/sectoral.yaml -j 4``.
    """
    from backtestlab.cli.results_cmds import _store as results_store
    from backtestlab.experiments.runner import ExperimentRunner, JobEvent
    from backtestlab.experiments.store import ExperimentStore

    spec = _load_spec(spec_file)
    plan = _plan(spec)
    _print_plan(plan, None)
    if dry_run:
        return
    store = ExperimentStore(results_store().engine)

    def on_event(e: JobEvent) -> None:
        color = VERDICT_COLOR.get(e.verdict or "")
        eta = f"  eta {_duration(e.eta_s)}" if e.eta_s is not None and e.index < e.total else ""
        tail = f"  {e.message}" if e.message else ""
        typer.secho(
            f"[{e.index:>{len(str(e.total))}}/{e.total}] {e.job.strategy}  {e.job.universe}  "
            f"{e.job.timeframe}  {e.status}  {e.verdict or ''}  "
            f"{_duration(e.elapsed_s)}{eta}{tail}",
            fg=color,
        )

    runner = ExperimentRunner(
        store,
        _ctx(),
        workers=workers,
        force=force,
        on_event=on_event,
        on_step=(lambda m: typer.secho(f"    {m}", fg=typer.colors.BRIGHT_BLACK))
        if verbose
        else None,
    )
    try:
        summary = runner.run(plan, fresh=fresh, retry_failed=not no_retry)
    except KeyboardInterrupt:
        typer.secho(
            "\nInterrupted. Progress is saved: run the same command again to resume.",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(130) from None
    typer.echo(
        f"\nExperiment {summary.experiment_id}: ran {summary.ran}, cached {summary.cached}, "
        f"already done {summary.already_done}, failed {summary.failed} "
        f"in {_duration(summary.elapsed_s)}"
    )
    _print_leaderboard(store, summary.experiment_id, sort=sort, top=top or None, out=out)
    if summary.failed:
        typer.secho(
            f"{summary.failed} job(s) failed: `backtestlab experiment status "
            f"{summary.experiment_id}` shows why; re-run the command to retry them.",
            fg=typer.colors.RED,
        )


def _print_plan(plan: Any, store: Any | None) -> None:
    spec = plan.spec
    runnable = plan.runnable
    skipped = [j for j in plan.jobs if j.skip_reason]
    typer.secho(f"Experiment {spec.experiment_id()}", bold=True)
    strategies = sorted({j.strategy for j in plan.jobs})
    universes = sorted({j.universe for j in plan.jobs})
    typer.echo(
        f"  {len(strategies)} strategies x {len(universes)} universes x "
        f"{len(spec.timeframes)} timeframes ({', '.join(spec.timeframes)}) = "
        f"{len(plan.jobs)} jobs ({len(runnable)} runnable, {len(skipped)} not applicable)"
    )
    combos = sum(j.n_combos for j in runnable)
    typer.echo(
        f"  {spec.start} .. {spec.end}   search {spec.search.method} on "
        f"{spec.search.objective} (min {spec.search.min_trades} trades), up to {combos:,} "
        "param sets in total"
    )
    for note in plan.notes[:6]:
        typer.secho(f"  note: {note}", fg=typer.colors.YELLOW)
    if len(plan.notes) > 6:
        typer.secho(f"  ... {len(plan.notes) - 6} more notes", fg=typer.colors.YELLOW)
    reasons: dict[str, int] = {}
    for j in skipped:
        reasons[j.skip_reason or ""] = reasons.get(j.skip_reason or "", 0) + 1
    for why, n in reasons.items():
        typer.secho(f"  skip {n} job(s): {why}", fg=typer.colors.BRIGHT_BLACK)


@experiment_app.command("plan")
@handle_errors
def plan_cmd(
    spec_file: Annotated[Path, typer.Argument(help="Experiment spec YAML.", metavar="SPEC")],
    show_jobs: Annotated[bool, typer.Option("--jobs", help="List every job.")] = False,
) -> None:
    """Show the job matrix a spec expands to, and what is already done."""
    spec = _load_spec(spec_file)
    plan = _plan(spec)
    _print_plan(plan, None)
    store = _store()
    exp_id = spec.experiment_id()
    try:
        rows = {r["key"]: r for r in store.jobs(exp_id)}
    except Exception:
        rows = {}
    cached = sum(
        1
        for j in plan.runnable
        if (rows.get(j.key, {}).get("status") not in ("DONE", "CACHED"))
        and store.cached(j.config_hash) is not None
    )
    done = sum(1 for j in plan.runnable if rows.get(j.key, {}).get("status") in ("DONE", "CACHED"))
    typer.echo(
        f"  progress: {done} done, {cached} more reusable from earlier experiments, "
        f"{len(plan.runnable) - done - cached} to run"
    )
    if show_jobs:
        for j in plan.jobs:
            status = rows.get(j.key, {}).get("status", "NEW")
            extra = f"  [{j.skip_reason}]" if j.skip_reason else ""
            typer.echo(
                f"  {j.strategy:<24} {j.universe:<28} {j.timeframe:<4} {len(j.symbols):>4} syms "
                f"{j.n_combos:>6} sets  {status}{extra}"
            )


# --------------------------------------------------------------------------- reading results


@experiment_app.command("list")
@handle_errors
def list_cmd(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """List experiments."""
    rows = _store().experiments()
    if as_json:
        typer.echo(json.dumps(rows, indent=2, default=str))
        return
    if not rows:
        typer.echo("No experiments yet. Start one with `backtestlab experiment run SPEC`.")
        return
    for r in rows:
        jobs = ", ".join(f"{k} {v}" for k, v in sorted(r["jobs"].items()))
        typer.echo(f"{r['id']:<40} {r['status']:<12} {r['updated_at']:%Y-%m-%d %H:%M}  {jobs}")


@experiment_app.command("status")
@handle_errors
def status_cmd(
    experiment: Annotated[str, typer.Argument(help="Experiment id (or prefix / name).")],
) -> None:
    """Job counts, failures and skipped jobs of an experiment."""
    store = _store()
    exp_id = store.resolve(experiment)
    counts = store.counts(exp_id)
    typer.secho(exp_id, bold=True)
    typer.echo("  " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for j in store.jobs(exp_id, ("FAILED",)):
        typer.secho(f"  FAILED {j['key']}", fg=typer.colors.RED)
        typer.echo("    " + (j["error"] or "").strip().splitlines()[-1])
    for j in store.jobs(exp_id, ("NO_DATA",))[:10]:
        typer.secho(f"  NO_DATA {j['key']}: {j['reason']}", fg=typer.colors.YELLOW)
    nd = counts.get("NO_DATA", 0)
    if nd > 10:
        typer.secho(f"  ... {nd - 10} more NO_DATA jobs", fg=typer.colors.YELLOW)
    for j in store.jobs(exp_id, ("SKIPPED",))[:5]:
        typer.secho(f"  SKIPPED {j['key']}: {j['reason']}", fg=typer.colors.BRIGHT_BLACK)


def _print_leaderboard(
    store: Any, exp_id: str, *, sort: str, top: int | None, out: Path | None = None, **flt: Any
) -> pd.DataFrame:
    from backtestlab.experiments.leaderboard import leaderboard, verdict_counts

    jobs = store.jobs(exp_id)
    board = leaderboard(jobs, sort_by=sort, **flt)
    counts = verdict_counts(jobs)
    typer.secho(f"\nLeaderboard: {exp_id}", bold=True)
    if counts:
        typer.echo("  " + "   ".join(f"{k} {v}" for k, v in counts.items()))
    print_board(board, top)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        flat = board.assign(flags=board["flags"].map(" ".join))
        flat.to_excel(out, index=False) if out.suffix.lower() == ".xlsx" else flat.to_csv(
            out, index=False
        )
        typer.echo(f"Leaderboard written to {out}")
    return board


@experiment_app.command("leaderboard")
@handle_errors
def leaderboard_cmd(
    experiment: Annotated[str, typer.Argument(help="Experiment id (or prefix / name).")],
    sort: Annotated[
        str,
        typer.Option(
            help="oos_objective | oos_expectancy | oos_profit_factor | "
            "oos_success_rate | oos_net_pnl | wfa_efficiency | is_objective."
        ),
    ] = "oos_objective",
    top: Annotated[int, typer.Option(help="Rows (0: all).")] = 25,
    hide: Annotated[
        str | None, typer.Option(help="Hide verdicts, e.g. OVERFIT,'LOW SAMPLE'.")
    ] = None,
    only: Annotated[str | None, typer.Option(help="Show only these verdicts.")] = None,
    strategy: Annotated[str | None, typer.Option("--strategy", "-s")] = None,
    universe: Annotated[str | None, typer.Option("--universe", "-u")] = None,
    tf: Annotated[str | None, typer.Option("--tf")] = None,
    min_oos_trades: Annotated[int, typer.Option(help="Hide jobs with fewer OOS trades.")] = 0,
    explain: Annotated[
        int, typer.Option(help="Print the warnings in words for the first N rows.")
    ] = 0,
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Write .csv or .xlsx.")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """IS vs OOS leaderboard with low-sample and overfit warnings (ranked by OOS)."""
    from backtestlab.experiments.leaderboard import leaderboard

    store = _store()
    exp_id = store.resolve(experiment)
    flt: dict[str, Any] = {
        "hide": _csv(hide),
        "only": _csv(only),
        "strategy": strategy,
        "universe": universe,
        "timeframe": tf,
        "min_oos_trades": min_oos_trades,
    }
    if as_json:
        board = leaderboard(store.jobs(exp_id), sort_by=sort, top=top or None, **flt)
        typer.echo(board.to_json(orient="records", indent=2))
        return
    board = _print_leaderboard(store, exp_id, sort=sort, top=top or None, out=out, **flt)
    if explain and not board.empty:
        jobs = {j["key"]: j for j in store.jobs(exp_id)}
        for _, r in board.head(explain).iterrows():
            res = jobs[r["job"]]["result"]
            typer.secho(
                f"\n{r['strategy']}  {r['universe']}  {r['timeframe']}: {r['verdict']}", bold=True
            )
            for f in res.get("flags", []) or [{"message": "no warnings"}]:
                typer.echo(f"  - {f['message']}")


@experiment_app.command("show")
@handle_errors
def show_cmd(
    experiment: Annotated[str, typer.Argument(help="Experiment id (or prefix / name).")],
    job: Annotated[str, typer.Argument(help="Job key STRATEGY|UNIVERSE|TF, or a row number.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Everything about one job: params, IS vs OOS, walk-forward, Monte Carlo, heatmap."""
    from backtestlab.experiments.heatmap import ascii_heatmap

    store = _store()
    exp_id = store.resolve(experiment)
    j = _find_job(store, exp_id, job)
    res = j["result"]
    if as_json:
        typer.echo(json.dumps(j, indent=2, default=str))
        return
    typer.secho(f"{j['strategy']}  {j['universe']}  {j['timeframe']}   [{j['status']}]", bold=True)
    if not res:
        typer.echo(f"  {j['reason'] or j['error'] or 'no result'}")
        return
    if res.get("status") != "ok":
        typer.echo(f"  {res.get('reason', res.get('status'))}")
        return
    typer.secho(f"  verdict: {res['verdict']}", fg=VERDICT_COLOR.get(res["verdict"]), bold=True)
    typer.echo(
        f"  symbols {len(res['symbols'])}"
        + (f" ({len(res['symbols_missing'])} without data)" if res["symbols_missing"] else "")
        + f"   IS {res['windows']['is'][0]}..{res['windows']['is'][1]}   "
        f"OOS {res['windows']['oos'][0]}..{res['windows']['oos'][1]}"
    )
    s = res["search"]
    typer.echo(
        f"  search: {s['method']}, {s['evaluated']} of {s['total_space']} param sets tried, "
        f"{s['eligible']} with enough trades"
    )
    typer.echo(f"  chosen params: {json.dumps(res['params'], default=str)}")
    typer.echo(
        f"  {'':<10}{'trades':>7}{'succ%':>8}{'exp Rs':>11}{'exp R':>8}{'PF':>7}"
        f"{'net P&L':>14}{'return%':>9}{'maxDD%':>8}"
    )
    for label, st in (("in-sample", res["is"]), ("out-sample", res["oos"])):
        typer.echo(
            f"  {label:<10}{_n(st.get('trades'), 0):>7}{_n(st.get('success_rate')):>8}"
            f"{_n(st.get('expectancy'), 0):>11}{_n(st.get('expectancy_r'), 2):>8}"
            f"{_n(st.get('profit_factor'), 2):>7}{_n(st.get('net_pnl'), 0):>14}"
            f"{_n(st.get('total_return_pct')):>9}{_n(st.get('max_drawdown_pct')):>8}"
        )
    wfa = res.get("wfa")
    if wfa:
        sm = wfa["summary"]
        cons = None if sm["consistency"] is None else 100 * sm["consistency"]
        typer.secho(
            f"\n  walk-forward: {sm['windows']} windows, efficiency {_n(sm['efficiency'], 2)}, "
            f"profitable OOS in {_n(cons, 0)}%",
            bold=True,
        )
        for w in wfa["windows"]:
            p = json.dumps(w["params"], default=str) if w["params"] else "(no eligible params)"
            typer.echo(
                f"    IS {w['is'][0]}..{w['is'][1]}  OOS {w['oos'][0]}..{w['oos'][1]}  "
                f"IS {_n(w['is_score'], 2)} ({w['is_trades']}) -> OOS {_n(w['oos_score'], 2)} "
                f"({w['oos_trades']})  {p}"
            )
    mc = res.get("monte_carlo")
    if mc:
        typer.secho(
            f"\n  Monte Carlo ({mc['runs']} shuffles of {mc['trades']} {mc['on']} trades): "
            f"max drawdown p50 {mc['dd_p50_pct']:.1f}%  p95 {mc['dd_p95_pct']:.1f}%  "
            f"p99 {mc['dd_p99_pct']:.1f}%  actual {mc['actual_dd_pct']:.1f}% "
            f"(better than {100 - mc['actual_percentile']:.0f}% of shuffles)",
            bold=True,
        )
    if res.get("stability"):
        typer.echo("")
        typer.echo(ascii_heatmap(res["stability"], res["objective"]))
    typer.echo("")
    for f in res["flags"]:
        color = typer.colors.RED if f["severity"] == "overfit" else typer.colors.YELLOW
        typer.secho(f"  ! {f['message']}", fg=color)
    if not res["flags"]:
        typer.secho("  no warnings", fg=typer.colors.GREEN)


def _find_job(store: Any, exp_id: str, ref: str) -> dict[str, Any]:
    if ref.isdigit():
        from backtestlab.experiments.leaderboard import leaderboard

        jobs = store.jobs(exp_id)
        board = leaderboard(jobs)
        idx = int(ref) - 1
        if not 0 <= idx < len(board):
            fail(f"No leaderboard row {ref}")
        ref = board.iloc[idx]["job"]
    found: dict[str, Any] = store.job(exp_id, ref)
    return found


@experiment_app.command("heatmap")
@handle_errors
def heatmap_cmd(
    experiment: Annotated[str, typer.Argument(help="Experiment id (or prefix / name).")],
    job: Annotated[str, typer.Argument(help="Job key STRATEGY|UNIVERSE|TF, or a row number.")],
    html: Annotated[
        Path | None, typer.Option("--html", help="Write an interactive HTML heatmap here.")
    ] = None,
) -> None:
    """Parameter-stability heatmap of a job (text, or HTML with --html)."""
    from backtestlab.experiments.heatmap import ascii_heatmap, write_html

    store = _store()
    exp_id = store.resolve(experiment)
    j = _find_job(store, exp_id, job)
    res = j["result"] or {}
    stab = res.get("stability")
    if not stab:
        fail("This job has no stability grid (no searched params, or no eligible param set)")
    typer.echo(ascii_heatmap(stab, res["objective"]))
    if html is not None:
        path = write_html(
            stab, res["objective"], html, f"{j['strategy']} / {j['universe']} / {j['timeframe']}"
        )
        typer.echo(f"Heatmap written to {path}")


@experiment_app.command("delete")
@handle_errors
def delete_cmd(
    experiment: Annotated[str, typer.Argument(help="Experiment id (or prefix / name).")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
) -> None:
    """Delete an experiment and its job results (other experiments keep their own)."""
    store = _store()
    exp_id = store.resolve(experiment)
    if not yes:
        typer.confirm(f"Delete experiment {exp_id} and all its job results?", abort=True)
    store.delete(exp_id)
    typer.echo(f"Deleted {exp_id}")
