"""Benchmark: N synthetic stocks x D1 x Y years through the same service path as the API / CLI.

    uv run python scripts/bench_universe.py --symbols 500 --years 10 --workers 8
    uv run python scripts/bench_universe.py --symbols 100 --profile          # cProfile, in-process

The dataset is random-walk daily bars on real NSE sessions (see ``--dir`` to reuse one between
runs). Nothing here touches Kite or your real data store: it works in its own directory.
"""

from __future__ import annotations

import argparse
import cProfile
import os
import pstats
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd


def make_dataset(root: Path, n_symbols: int, years: int) -> None:
    from backtestlab.core.enums import Exchange, Segment
    from backtestlab.core.market import IST
    from backtestlab.core.models import Instrument
    from backtestlab.core.timeframe import Timeframe
    from backtestlab.data.calendar import load_calendar
    from backtestlab.data.db import MetaDB
    from backtestlab.data.store import ParquetStore

    db = MetaDB(root / "meta.db")
    store = ParquetStore(root / "candles", db)
    sessions = load_calendar().sessions(date(2024 - years + 1, 1, 1), date(2024, 12, 31))
    index = pd.DatetimeIndex([pd.Timestamp(d, tz=IST) for d in sessions]).as_unit("ns")
    n = len(index)
    for k in range(n_symbols):
        rng = np.random.default_rng(k)
        log = np.cumsum(rng.normal(0.0003, 0.015, n)) + 0.25 * np.sin(2 * np.pi * np.arange(n) / 90)
        close = (500 + 20 * (k % 50)) * np.exp(log)
        open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.002, n))
        frame = pd.DataFrame(
            {
                "open": open_.round(2),
                "high": (np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.004, n)))).round(2),
                "low": (np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.004, n)))).round(2),
                "close": close.round(2),
                "volume": rng.integers(50_000, 500_000, n).astype(float),
            },
            index=index,
        )
        inst = Instrument(
            instrument_token=100_000 + k,
            tradingsymbol=f"BENCH{k:03d}",
            exchange=Exchange.NSE,
            segment=Segment.EQUITY,
        )
        store.write(inst, Timeframe.D1, frame, source="bench")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--symbols", type=int, default=500)
    ap.add_argument("--years", type=int, default=10)
    ap.add_argument("--strategy", default="sma_crossover")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--fast", action="store_true", help="vectorised path where supported")
    ap.add_argument("--profile", action="store_true", help="cProfile the run (use workers=1)")
    ap.add_argument("--dir", type=Path, default=Path("/tmp/backtestlab-bench"))
    args = ap.parse_args()

    root: Path = args.dir
    root.mkdir(parents=True, exist_ok=True)
    os.environ |= {
        "DATA_DIR": str(root),
        "DATABASE_URL": f"sqlite:///{root / 'meta.db'}",
        "RESULTS_DATABASE_URL": f"sqlite:///{root / 'results.db'}",
        "LOG_LEVEL": "WARNING",
    }
    marker = root / f"dataset-{args.symbols}x{args.years}"
    if not marker.exists():
        t = time.perf_counter()
        make_dataset(root, args.symbols, args.years)
        marker.touch()
        print(f"dataset generated in {time.perf_counter() - t:.1f}s")

    from backtestlab.services.backtests import BacktestRequest, run_backtests
    from backtestlab.services.universes import UniverseSelector

    req = BacktestRequest(
        strategy=args.strategy,
        universe=UniverseSelector(symbols=[f"BENCH{k:03d}" for k in range(args.symbols)]),
        timeframes=["1D"],
        workers=args.workers,
        fast=args.fast,
    )
    prof = cProfile.Profile() if args.profile else None
    t0 = time.perf_counter()
    if prof:
        prof.enable()
    out = run_backtests(req)
    if prof:
        prof.disable()
    dt = time.perf_counter() - t0
    run = out["runs"][0]
    print(
        f"{args.symbols} symbols x {args.years}y D1, {args.strategy}, workers={args.workers}, "
        f"fast={args.fast}: {dt:.1f}s ({dt / args.symbols * 1000:.0f} ms/symbol), "
        f"{run['trades']} trades, net_pnl={run['net_pnl']}"
    )
    if prof:
        stats = pstats.Stats(prof).sort_stats("cumulative")
        stats.print_stats(35)
        pstats.Stats(prof).sort_stats("tottime").print_stats(25)


if __name__ == "__main__":
    main()
