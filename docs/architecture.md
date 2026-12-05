# Architecture

```
            Kite Connect                 vendor CSV / Parquet            sample (synthetic)
                 |                               |                               |
          data/kite_fetcher            data/sources/files              backtestlab/sample.py
                 \_______________________________|_______________________________/
                                                 v
        data/store.py  Parquet files  +  DuckDB `candles` view        (candles, per symbol/timeframe)
        data/db.py     SQLite metadata: instruments, series, fetch jobs, quality, sector map
                                                 |
                       data/resampler.py: 1H -> 4H, 1D -> 1W / 1M, cached, bar_start / bar_end
                                                 v
 indicators/  patterns/  strategies/  sdk/        plugins: pure functions of bars -> signals
                                                 v
        engine/   bar-by-bar broker simulation: fills, costs, slippage, sizing, F&O, portfolios
                                                 v
        results/  SQLAlchemy + Alembic: runs, trades, outcomes, metrics, equity   (SQLite | Postgres)
        experiments/  grids, optimisation, walk-forward, Monte Carlo, overfit flags
                                                 v
   services/  (one function per use case)  <--  api/ (FastAPI)   cli/ (Typer)   dashboard/ (Streamlit)
   scheduler/ daily jobs (instrument sync, candle update, option-chain capture)
```

## Layers and the rules between them

- **`core/`** holds the domain: models, enums, the plugin interfaces and the registry. It
  imports no infrastructure (no Kite, DB, web, Typer); `tests/test_architecture.py` enforces it.
- **`data/`** talks to Kite and storage. Everything is **Asia/Kolkata**; bars are labelled by
  their *open* time, and resampled frames also carry `bar_start` / `bar_end`.
- **`engine/`** consumes bar frames and plugins and never touches Kite or the databases.
- **`services/`** is the application layer: the CLI, the API and the scheduler call the same
  functions (`run_backtests`, `run_fetch`, `run_option_capture`, ...), so behaviour cannot drift
  between them.
- **`api/`**, **`cli/`**, **`dashboard/`** are thin shells. Long API work is a job (a worker
  process) you poll at `/jobs/{id}`.

## Plugins

Strategies, indicators, patterns, cost / slippage / fill models, sizers, outcome classifiers and
data sources are classes registered with a decorator (`@register_strategy("name")`, ...).
They are found in three places: the built-in packages, `PLUGINS_DIR`, and Python entry points
in the group `backtestlab.<kind>`. Every plugin has a pydantic `params_model`, which gives
validation, JSON-schema forms in the dashboard, and optimisation ranges.

## No lookahead, by construction

A strategy only ever sees a `BarView` ending at the current bar, higher-timeframe bars are
exposed only once they have *closed* (`bar_end`), signals made on a bar's close fill at the next
bar's open, and `tests/strategies/test_samples.py` cuts the data at a date and checks no
earlier signal changes.

## Storage

| What | Where | Why |
|---|---|---|
| Candles | Parquet under `DATA_DIR/candles/`, DuckDB view for SQL | Columnar, fast scans, one file per series |
| Instruments, series metadata, fetch jobs, sector map, quality | SQLite `DATABASE_URL` (always SQLite, WAL) | Small, transactional, no server |
| Runs, trades, metrics, equity, experiments, pattern events | `RESULTS_DATABASE_URL`: SQLite by default, **Postgres** in Docker | Written by many processes, queried by the dashboard |
| Kite session, job state, scheduler log | `DATA_DIR` (`.kite_session.json` mode 0600, `jobs/`, `schedule/runs.jsonl`) | |

## Testing

`pytest` runs ~900 tests on synthetic data (no network, no Kite). Golden-file tests in
`tests/golden/` pin the results of every sample strategy, the indicator values and the pattern
detections; see [operations.md](operations.md#golden-files).
