"""Fetch intraday bars for the days a BTST run traded: each signal day and the morning after.

    uv run python scripts/fetch_btst_intraday.py                    # latest btst_momentum run
    uv run python scripts/fetch_btst_intraday.py --run d55c1907c678 --window 30
    uv run backtestlab data fetch --resume JOB_ID                   # if interrupted

Rather than years of continuous 5-minute history, each stock's trade dates are grouped into
windows of at most ``--window`` calendar days and one Kite request is made per window, so the
stored 5-minute series is sparse: it covers the entry and exit sessions of every trade (and
whatever falls inside the same windows). Needs a valid Kite session (`backtestlab kite login`).
"""

from __future__ import annotations

import argparse
from datetime import datetime, time

import pandas as pd

from backtestlab.cli.data_cmds import _ctx, _run_job
from backtestlab.core.enums import Exchange
from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.kite_fetcher import FetchTask
from backtestlab.services.btst import load_trades


def windows(dates: list[pd.Timestamp], width: int) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    out: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    for d in sorted(set(dates)):
        if out and (d - out[-1][0]).days < width:
            out[-1] = (out[-1][0], d)
        else:
            out.append((d, d))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", default=None, help="btst_momentum run id (default: latest)")
    ap.add_argument("--window", type=int, default=30, help="Max calendar days per request")
    ap.add_argument("--interval", default="5minute", help="Kite interval (default 5minute)")
    args = ap.parse_args()

    ctx = _ctx()
    tf = Timeframe.parse(args.interval)
    rid, trades = load_trades(args.run)
    tasks: list[FetchTask] = []
    missing = []
    for sym, g in trades.groupby("symbol"):
        found, _ = ctx.master.get_many(Exchange.NSE, [str(sym)])
        if not found:
            missing.append(sym)
            continue
        inst = found[0]
        for start, end in windows([*g["date"], *g["exit_date"]], args.window):
            tasks.append(
                FetchTask(
                    inst,
                    tf,
                    datetime.combine(start.date(), time(0, 0), tzinfo=IST),
                    datetime.combine(end.date(), time(23, 59), tzinfo=IST),
                )
            )
    if missing:
        print(f"Not in the NSE master (skipped): {', '.join(missing)}")
    job = ctx.bulk.create_job(tasks, f"btst intraday {tf.value} for run {rid}")
    print(f"Job {job}: {len(tasks)} requests for {trades['symbol'].nunique()} stocks.")
    print(f"Resume with `backtestlab data fetch --resume {job}`.")
    result = _run_job(ctx, job)
    raise SystemExit(0 if result.ok else 1)


if __name__ == "__main__":
    main()
