# Results & success-rate analytics

Every `backtestlab backtest run` is saved to the results database (`--no-save` to skip):
the run's identity, every trade with its outcome, metrics overall and by group, and the
equity curve. `backtestlab results ...` reads it back.

```bash
backtestlab backtest run rsi_mean_reversion --universe NIFTYPHARMA --tf 4H --from 2021-01-01
backtestlab results runs
backtestlab results show 3f2a9c --by industry
backtestlab results leaderboard --group-by industry,timeframe
backtestlab results leaderboard --industry Healthcare --tf 4H         # best strategy there
backtestlab results leaderboard -g industry,timeframe --matrix --value expectancy
backtestlab results trades --industry Healthcare --outcome FAILURE --year 2023
backtestlab results trades --pattern double_bottom --out pattern_trades.xlsx
backtestlab results export 3f2a9c --format xlsx --out exports/
backtestlab results tearsheet 3f2a9c --open
backtestlab results reclassify 3f2a9c --outcome r_multiple --outcome-set min_r=1.5
```

Run ids accept any unique prefix.

## Database

`RESULTS_DATABASE_URL` (any SQLAlchemy URL; default `sqlite:///DATA_DIR/results.db`, kept apart
from the metadata database). The schema is managed by Alembic
(`backtestlab/results/migrations`) and migrated automatically the first time a command opens
the database; `backtestlab results db` prints the URL and revision.

| Table | Contents |
|---|---|
| `strategies` | name, version, SHA-256 of the strategy source (plus the YAML file for rule strategies), params JSON Schema |
| `backtest_runs` | id, strategy + version, params, config hash, universe (name + symbols), segment, execution, primary and all timeframes, date range, capital, cost profile (the engine settings), outcome rule + params, started / finished, status (`RUNNING` / `COMPLETED` / `FAILED` with the error), git commit (`-dirty` when the tree had changes), data snapshot (first / last bar and row count of every series read), engine notes, label |
| `trades` | run, instrument (the traded contract), symbol (the signal series), industry, sector, segment, timeframe, side, product, entry / exit time and price, quantity, gross / net P&L, costs (charges + slippage, and the full breakdown), return %, initial risk, R multiple, MAE, MFE, bars held, exit reason, outcome, pattern, signal metadata |
| `run_metrics` | (run, scope, scope key, metric) -> value; scope is `overall`, `symbol`, `industry`, `sector`, `segment`, `timeframe` or `year` |
| `equity_curve` | (run, timestamp) -> equity, drawdown |
| `experiments`, `experiment_jobs` | batch experiments and their job queue / results (see [experiments.md](experiments.md)) |
| `pattern_events`, `pattern_outcomes` | detected patterns and their forward outcome per horizon, copied from the pattern store with `backtestlab results sync-patterns` |

Timestamps are stored in UTC and returned in IST. Industry / sector come from the sector map
on the run's end date. To change the schema: edit `results/schema.py`, then

```bash
uv run alembic -x url=sqlite:///./scratch.db upgrade head
uv run alembic -x url=sqlite:///./scratch.db revision --autogenerate -m "describe change"
```

and review the new file in `migrations/versions/`. A test fails if the models and the
migrations drift apart.

## Outcomes

Each run is judged by one outcome classifier, chosen with `--outcome NAME --outcome-set K=V`
and stored with the run. `results reclassify` re-judges a stored run with another rule and
recomputes its metrics (benchmarks are kept).

| Classifier | SUCCESS | FAILURE | BREAKEVEN |
|---|---|---|---|
| `net_pnl` (default) | net P&L after all costs > `breakeven_band` | < -`breakeven_band` | within the band (default 0: exactly 0) |
| `exit_reason` | target hit (`success_reasons`) | stop hit (`failure_reasons`) | other exits judged on net P&L |
| `r_multiple` | net R >= `min_r` (default 1) | anything else outside the band | net P&L within `breakeven_band` |
| `return_within` | net return >= `min_return_pct` closed within `max_bars` bars | anything else outside the band | net P&L within `breakeven_band` |
| `return_pct` | net return % > `success_pct` | < -`failure_pct` | between |

R = net P&L / initial risk, where initial risk = |entry - initial stop| x quantity on the signal
series (x 0.5 delta for options, as the sizer assumes). Trades without a stop have no R;
`r_multiple` judges them on net P&L. `return_within` judges the closed trade, not the path
inside it.

## Metrics

* **Success rate** = successes / (successes + failures) x 100; breakevens are counted and
  shown separately, never in the rate. Each rate carries a 95% **Wilson** score interval, and
  fewer than 30 decided trades (`--confidence-trades`) is labelled **low confidence**.
* **Wins / losses**, **avg win / avg loss**, **payoff ratio** (avg win / |avg loss|),
  **profit factor** (gross wins / |gross losses|), **best / worst trade** and **streaks** use
  the sign of net P&L. **Expectancy** is mean net P&L per trade (rupees) and mean R over trades
  that had a stop.
* **Total return, CAGR, max drawdown, Sharpe, Sortino, Calmar** come from the equity curve,
  sampled at each IST day's last bar (risk-free rate 0, annualised by the sampling: 252, 52 or
  12 periods a year). These are run-level only: groups get the trade statistics.
* **Exposure %** = time with a position open / (run span x symbols), overlaps counted once.
* **Benchmarks**: buy-and-hold of the traded symbols (equal weight, first to last close in the
  run's dates) and an index: the narrowest sectoral index holding every symbol (NIFTY PHARMA,
  NIFTY IT, ...) or else NIFTY 50; `--benchmark "NIFTY BANK"` overrides it. Index bars are read
  from the store, so fetch them once:
  `backtestlab data fetch --symbols "NIFTY 50" --interval day`. Excess returns are in
  percentage points.

## Leaderboards

`results leaderboard` groups trades by strategy and the `--group-by` columns (`industry`,
`sector`, `timeframe`, `segment`, `year`, `symbol`, `pattern`, `side`, `exit_reason`,
`strategy_version`, `run_id`), ranks them by `--sort` (success rate by default; `expectancy`,
`expectancy_r`, `profit_factor`, `success_rate_low` for the pessimistic end of the interval,
...), and filters with `--strategy --industry --sector --tf --segment --year --pattern --since
--until`. Repeating a run with the same config does not double count: only the newest
completed run per (strategy, config hash) is used unless `--all-runs`. `--matrix` pivots to
strategy x group cells of `--value`. `--out board.csv|.xlsx` saves either view.

## Exports and tearsheets

* `results export RUN` writes `RUN_trades.csv`, `RUN_metrics.csv` (every scope) and
  `RUN_equity.csv`; `--format xlsx` one workbook with run, metrics, metrics-by-group, trades and
  equity sheets.
* `results trades ... --out FILE.csv|.xlsx` exports any trade selection; the workbook adds
  success-rate sheets by symbol, industry, sector, timeframe, year and exit reason.
* `results tearsheet RUN` writes an HTML page: headline metrics, success rate with its interval
  and confidence flag, equity and drawdown charts, benchmarks, R distribution, breakdowns by
  symbol / industry / year / exit reason, the trade list and the run's identity. Plotly loads
  from its CDN.

## In Python

```python
from backtestlab.results.store import ResultStore
from backtestlab.results.leaderboard import leaderboard

store = ResultStore.open("sqlite:///data_store/results.db")
trades = store.trades(latest_only=True, timeframe="4H")
leaderboard(trades, ["industry"], sort_by="expectancy", min_trades=30)
```
