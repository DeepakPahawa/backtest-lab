# Performance

## The benchmark

`scripts/bench_universe.py` backtests N synthetic stocks over Y years of **daily** bars through
the same path as the API and CLI (`services.backtests.run_backtests`: load from Parquet, resample,
run, record to the results database). `make bench` = 500 stocks x 1D x 10 years (2,500 bars each,
1.2M bars) with `sma_crossover` on 8 worker processes.

```bash
uv run python scripts/bench_universe.py --symbols 500 --years 10 --workers 8
uv run python scripts/bench_universe.py --symbols 100 --profile     # cProfile, in-process
```

Machine for the numbers below: Apple Silicon, 12 cores, 24 GB, SSD. Dataset generation (about
2 s) is not included.

| 500 x 1D x 10y, `sma_crossover` | before | after |
|---|---|---|
| 1 process | 31.2 s | **12.8 s** |
| 8 processes (`--workers 8`) | 13.1 s | **5.3 s** |
| 8 processes, `--fast` (vectorised path) | 8.5 s | **3.6 s** |
| `rsi_mean_reversion`, 8 processes | not measured | 3.7 s |

Results are identical before and after (14,000 trades, same net P&L to the paisa), and the golden
files pass unchanged on the old code and the new.

**You did not give a target time ("under X minutes"); this is 5 seconds for the whole run,
so a minutes-scale target is met with a wide margin.** Treat it as a floor, not a promise for your
runs: daily bars are the cheapest case, cost grows with bars (1H is about 7x more bars per symbol-year;
the event loop is linear in bars), strategies that compute heavy indicators or patterns cost more,
and a cold disk cache adds to the load phase.

## What was slow, and what changed

Profile of the first run (event loop, 1 process): 40% of the time was in
`BarView.value`, which did `df[column].to_numpy()[i]`: building a pandas Series and converting
Arrow-backed data on **every** read, ~300k times per 60 symbols.

1. **Column cache in `core/bars.py`** (`column_array`): the numpy array of each frame column
   is made once per frame and indexed afterwards. Keyed on the frame, dropped when the frame is
   garbage collected, relies on the existing contract that a `BarView`'s frame is read-only.
2. **Vectorised session closes in `data/timeframes.py`** (`session_closes`): the bar-end of
   every bar was built with one Python `Timestamp` per bar (1.1 s per 100 symbols); now it is
   `normalize() + 15:30` with the few special sessions patched individually.
3. **Charges schedule loaded once per run** (`engine/costs/zerodha.py`): the YAML path was resolved
   and `stat`-ed twice per fill (15k times per 100 symbols).

Equivalence is covered by `tests/test_hotpaths.py` (the vectorised closes against the per-day
reference, including special sessions) and the golden files.

## Where the time goes now (100 symbols, profiled)

About 70% in the engine (`simulate`, the bar loop: per-bar `Position.on_bar` copies, marking open
positions, `Timestamp` boxing), 15% loading and resampling from Parquet, 12% recording the run to the
results database, the rest imports. Next candidates if you need more, in order of payoff:
(1) make `Position.on_bar` a mutable update instead of a pydantic `model_copy` per bar per
position; (2) route more strategies through the vectorised path (`--fast`: `VectorSignals`);
(3) cache the loaded D1 frames per symbol across the timeframes of one request.

## Parallelism and caching, as shipped

- `--workers N` (`EngineConfig.workers`) runs isolated-mode symbols in a process pool, results in
  input order. It needs a picklable strategy; otherwise it falls back to serial. Scaling from 1 to
  8 processes was 2.4x here (the load, record and pool start-up are serial), so more cores help
  less than you would hope.
- Portfolio mode (shared capital) is one event loop and does not parallelise across symbols.
- Indicators are computed once per strategy requirement and cached (`indicators/cache.py`);
  resampled frames are cached on disk keyed by a fingerprint of the base series and the calendar.
- DuckDB reads Parquet for ad-hoc SQL (`backtestlab data sql`); the engine reads frames directly.
