# BacktestLab

Modular backtesting platform for Indian markets (NSE/BSE equities, NFO futures & options),
using Zerodha Kite Connect historical data.

## Quick start

**Docker** (dashboard + API + daily scheduler + Postgres, with synthetic demo data preloaded):

```bash
cp .env.example .env              # add KITE_API_KEY / KITE_API_SECRET to use real data
docker compose up --build
# dashboard http://localhost:8501   API docs http://localhost:8000/docs
```

Then log in to Kite from the dashboard's Data page (see [docs/kite-setup.md](docs/kite-setup.md)).
Kite tokens expire daily around 06:00 IST, so log in each trading day before 16:00, when the
scheduler syncs instruments, tops up candles and captures the option chain
([docs/operations.md](docs/operations.md)).

**Local**:

```bash
uv sync --extra dashboard
cp .env.example .env   # fill in Kite credentials
uv run pre-commit install
make ci                # lint, types, tests, coverage floors
uv run backtestlab sample load       # synthetic demo data, no Kite needed
uv run backtestlab plugins list
```

Documentation index: [docs/README.md](docs/README.md): architecture, add a strategy / indicator /
pattern / data source, cost assumptions and [known limitations](docs/limitations.md) (survivorship
bias, expired options, corporate actions): read the last one before trusting a result.

## ETF Trend Plan alerts on Telegram (Mac Mini)

Every trading day the scheduler scans your watched ETFs (EMA 9/26 cross-up, RSI(14) > 50, Nifty
above its 50-day SMA) and messages the ones that trigger. Read-only: it never places an order.

**One-time setup** (details in [docs/etf-trend-alerts.md](docs/etf-trend-alerts.md)):

1. Put `KITE_API_KEY`, `KITE_API_SECRET`, `SCHEDULE__TREND_ALERTS=true`, `LIVE__TELEGRAM_BOT_TOKEN`,
   `LIVE__TELEGRAM_CHAT_ID` and `LIVE__PUBLIC_URL=http://localhost:8000` in `.env`.
2. Set the Kite app's redirect URL to `http://localhost:8000/kite/callback`.
3. Install the always-on API and scheduler (launchd), then check:

   ```bash
   deploy/macos/install.sh
   uv run backtestlab alerts doctor
   ```

4. Pick your ETFs on the React app's Watch alerts page, or `uv run backtestlab alerts select`.

**Every trading day:** log in to Kite (the token expires ~06:00 IST), then check `alerts doctor`.
You get single-ETF messages 15:00 to 15:10 and a summary at 15:15. The exact steps are in
[docs/morning-routine.md](docs/morning-routine.md); the command cheat-sheet is
[docs/daily-checklist.md](docs/daily-checklist.md).

```bash
uv run backtestlab kite login        # daily login
uv run backtestlab alerts doctor     # health check, sends nothing
uv run backtestlab alerts scan       # today's triggers now, prints only (--notify to send)
```

## Layout

| Package | Role |
|---|---|
| `core/` | Domain models, enums, plugin interfaces, registry (no Kite/DB/web deps) |
| `data/` | Kite client, fetchers, Parquet store, resampler, universe, sector map |
| `indicators/`, `patterns/`, `strategies/` | Plugins, auto-discovered by the registry |
| `engine/` | Backtest loop, broker sim, cost models, sizing |
| `results/` | Persistence, metrics, success-rate analytics |
| `experiments/` | Batch experiments: job queue, optimisation, walk-forward, Monte Carlo, overfit flags |
| `services/` | One function per use case, shared by the API, CLI and scheduler |
| `api/`, `cli/`, `dashboard/` | FastAPI, Typer, Streamlit |
| `scheduler/` | Daily jobs: instrument sync, candle update, option-chain capture |

## Plugins

Every strategy, indicator, pattern, cost/slippage/fill model, sizer, outcome classifier and
data source is a plugin: a class implementing an interface from `core/interfaces.py`,
registered by name with a decorator from `core/registry.py`.

```python
from pydantic import Field
from backtestlab.core.interfaces import Params, Strategy, StrategyContext
from backtestlab.core.registry import register_strategy


class MyParams(Params):
    period: int = Field(default=20, ge=2, description="Lookback")


@register_strategy("my_strategy")
class MyStrategy(Strategy[MyParams]):
    """One-line summary shown by `backtestlab plugins list`."""

    params_model = MyParams
    version = "1.0.0"

    def on_bar(self, ctx: StrategyContext): ...
```

Plugins are discovered automatically from:

1. the built-in packages (`strategies/`, `indicators/`, `patterns/`, `engine/costs/`, ...);
2. `PLUGINS_DIR` (or `backtestlab --plugins-dir DIR ...`): every public `.py` file or package;
3. entry points in the group `backtestlab.<kind>`, e.g. `backtestlab.strategies`.

Files starting with `_` are skipped. `backtestlab plugins show <kind> <name>` prints a
plugin's params JSON Schema, which the API/UI uses to render config forms.

## Indicators

`sma`, `ema`, `rsi`, `vwap` (session intraday, anchored on 1D+) and `atr`, plus crossover /
slope helpers and a cache. See [docs/indicators.md](docs/indicators.md), including how to add
one in ~20 lines.

```bash
backtestlab indicators list
backtestlab indicators compute RELIANCE H4 RSI --length 14 --source hlc3
```

## Patterns

20 chart patterns (double/triple tops and bottoms, head & shoulders, triangles, wedges, flags,
pennants, cup & handle, rectangles, channels, support/resistance zones) and 15 candlestick
patterns, all `PatternDetector` plugins on any timeframe. Each event is reported on the bar
whose close confirms it, with key points, breakout level, target and invalidation. Every
detected pattern is stored with its forward outcome for per-timeframe / per-industry success
rates. See [docs/patterns.md](docs/patterns.md).

```bash
backtestlab patterns scan --universe NIFTY50 --tf D1 --since 2024-01-01
backtestlab patterns chart 42            # candlestick chart of pattern #42 (HTML)
backtestlab patterns stats --by pattern,timeframe,industry
```

## Strategies

A strategy is one file in `backtestlab/strategies/` (or `PLUGINS_DIR`): a Python class built
on `backtestlab.sdk` (typed params with optimisation ranges, declared timeframes / indicators /
patterns, `on_bar(ctx)`, built-in stop / target / ATR / trailing / time / indicator /
end-of-day exits), or a YAML rule file using a safe expression language
(`"EMA(50, close)[D1] > EMA(200, close)[D1]"`, never `eval`-ed). Signals are made on the
underlying; an execution mapper trades the stock, its future, or an option chosen by rule, so
any strategy runs on any segment unchanged. See [docs/strategies.md](docs/strategies.md).

```bash
backtestlab strategy list
backtestlab strategy new my_strategy            # .py + test + run config (--rules for YAML)
backtestlab strategy run rsi_ema_pullback RELIANCE --from 2023-01-01
backtestlab strategy run sma_crossover NIFTY --execute option --strike ATM --expiry weekly
```

## Market data (Kite Connect)

One-time: create a Kite Connect app, put `KITE_API_KEY` / `KITE_API_SECRET` in `.env`, and set
the app's redirect URL to `http://127.0.0.1:5000/kite/callback` (`KITE_CALLBACK_PORT`).

```bash
backtestlab kite login                 # browser login; caches today's token (mode 0600)
backtestlab kite login --no-callback   # or paste the request_token / redirect URL
backtestlab data instruments sync      # NSE, BSE, NFO, BFO master (expired contracts kept)
backtestlab data fetch --universe NIFTY50 --interval day --from 2020-01-01
backtestlab data fetch --universe NIFTY50 --interval 60minute --from 2023-01-01
backtestlab data fetch --symbols NIFTY --continuous --interval day   # continuous futures
backtestlab data update                # incremental, for everything already stored
backtestlab data check                 # quality report -> data_quality table
backtestlab data ls | show TCS | sql "SELECT symbol, count(*) FROM candles GROUP BY 1"
```

The access token expires daily around 06:00 IST; any command that hits an expired token exits
with code 2 and asks you to log in again. Interrupted fetch jobs resume with
`backtestlab data fetch --resume JOB_ID` (`backtestlab data jobs` lists them).

- **Storage**: Parquet under `DATA_DIR/candles/{exchange}/{segment}/{symbol}/{timeframe}.parquet`
  (1/3/5/10-minute data split by year), a DuckDB `candles` view over all of it, and metadata
  (instruments, request limits, jobs, series, quality reports) in the SQLite `DATABASE_URL`.
- **Request limits** per interval live in the `interval_limits` table:
  `backtestlab data limits --set minute=60`.
- **Rate limit**: `KITE_HIST_RATE` requests/s (default 3) with exponential backoff on 429s and
  network errors (`KITE_MAX_RETRIES`).
- **Options**: Kite has no history for expired contracts. Run
  `backtestlab data capture-options --underlying NIFTY --expiries 2` every trading day after the
  close, and import older data from another vendor with `backtestlab data import FILE ...` or the
  `files` data source.
- **Holidays**: `backtestlab/data/config/nse_holidays.yaml` (override with
  `DATA_DIR/nse_holidays.yaml`); verify it against NSE's circular each year.
- **Symbol lists**: `--universe NIFTY50` above reads a plain symbol list
  (`backtestlab data universe sync NIFTY50` refreshes it). For industries, sectors and
  derivatives use `backtestlab universe` (below).
- **Corporate actions**: `backtestlab data adjust actions.csv` back-adjusts stored series for
  splits/bonuses (`exchange,symbol,ex_date,action,ratio`), each action applied once.
- Read data back through the `store` data source: `registry.data_sources.create("store")`.

## Universes

Kite's instrument dump has no industry or sector, so BacktestLab keeps its own sector map and
index membership history, loaded from NSE index constituent CSVs (which carry an "Industry"
column). A snapshot of 25 broad and sectoral indices (NIFTY 50/100/200/500, BANK, IT, PHARMA,
AUTO, FMCG, METAL, REALTY, ENERGY, PSU BANK, FIN SERVICE, MEDIA, ...) is bundled and loaded on
first use.

```bash
backtestlab universe show --industry "Automobile and Auto Components"
backtestlab universe show --index "NIFTY 500" --industry "Information Technology"
backtestlab universe show --index "NIFTY BANK" --segment FUTURES              # near month
backtestlab universe show --symbol BANKNIFTY --segment OPTIONS --expiry weekly --type CE
backtestlab universe show --symbol NIFTY --segment OPTIONS --strikes ATM-2,ATM,ATM+2 --type CE,PE
backtestlab universe show --symbol BANKNIFTY --segment FUTURES --expiry continuous --roll-days 2
backtestlab universe show --spec my_universe.yaml --date 2025-06-30 --json
backtestlab universe sync                  # today's NSE constituents as a new dated snapshot
backtestlab universe import old.csv --index "NIFTY IT" --as-of 2021-01-01
backtestlab universe overrides sectors.yaml  # manual industry / sector fixes
backtestlab universe indices | industries --index "NIFTY 500"
```

A universe spec is YAML (`--save-spec` writes one from flags):

```yaml
universe:
  segment: EQUITY            # EQUITY | FUTURES | OPTIONS | INDEX
  exchange: NSE
  include: { indices: ["NIFTY 500"], industries: ["Information Technology"], symbols: [] }
  exclude: { symbols: ["YESBANK"] }
  filters: { min_avg_volume: 100000, min_price: 50 }   # from stored daily bars
  futures: { expiry: near, roll_days_before_expiry: 2, roll_cost_bps: 2 }
  options: { expiry: weekly, expiry_offset: 0, strikes: [ATM], option_types: [CE] }
```

- `indices` give the base set, `industries` / `sectors` / `macro_sectors` narrow it, `symbols`
  add to it, `exclude` removes. For FUTURES / OPTIONS, `indices` mean the constituents'
  contracts; name an index's own underlying in `symbols` (`BANKNIFTY` or `NIFTY BANK`).
- **History**: membership and industry on a date come from the latest snapshot on or before it.
  NSE only publishes current lists, so run `universe sync` regularly (or import dated CSVs);
  dates before the first snapshot are flagged as survivorship-biased.
- **Derivatives** come from the stored instrument history, so keep `data instruments sync`
  running daily: lot and tick sizes are the ones valid on the resolve date, and expired
  contracts stay resolvable. ATM uses the underlying's last stored close (`--spot` overrides;
  today it falls back to Kite LTP when logged in). `weekly` on an underlying with only monthly
  expiries (BANKNIFTY since Nov 2024) uses the nearest monthly and says so.

## Backtest engine

Bar-by-bar broker simulation: next-open / same-close fills, limit and stop orders, a
configurable intrabar rule (stop first by default), Zerodha charges from a dated rates file,
slippage, sizers, intraday-only equity shorts, F&O lots / expiry / rollover / margin,
portfolio mode with shared capital and parallel isolated runs. See
[docs/engine.md](docs/engine.md).

```bash
backtestlab backtest run rsi_mean_reversion TCS --from 2020-01-01 --explain 3 --csv tcs.csv
```

## Experiments & robustness

`backtestlab experiment run spec.yaml` runs strategies x universes x timeframes x a parameter
grid (e.g. every strategy on every NIFTY sectoral index's constituents on 1H, 4H, 1D, 1W, 1M),
optimises in-sample (grid / random / optional Optuna), tests out-of-sample, walks forward,
Monte Carlo shuffles trades for a drawdown distribution, and draws parameter-stability
heatmaps. The leaderboard shows IS next to OOS, ranked by OOS, with low-sample and overfit
warnings. A resumable queue skips jobs whose config hash already exists. See
[docs/experiments.md](docs/experiments.md).

```bash
backtestlab experiment run docs/examples/sectoral_sweep.yaml -j 4
backtestlab experiment leaderboard sectoral-sweep --hide OVERFIT --explain 5
backtestlab experiment show sectoral-sweep 1       # walk-forward, Monte Carlo, heatmap
```

## Results & success rates

Every backtest run is saved (SQLAlchemy + Alembic, `RESULTS_DATABASE_URL`, default
`DATA_DIR/results.db`) with every trade and its outcome (SUCCESS / FAILURE / BREAKEVEN under a
pluggable rule stored with the run), metrics overall and by symbol / industry / sector /
segment / timeframe / year, the equity curve and a benchmark comparison. Success rate is
successes / (successes + failures) with a 95% Wilson interval and a low-confidence flag under
30 trades. See [docs/results.md](docs/results.md).

```bash
backtestlab results leaderboard --group-by industry,timeframe
backtestlab results leaderboard --industry Healthcare --tf 4H   # best strategy there
backtestlab results trades --industry Healthcare --outcome FAILURE
backtestlab results show RUN --by symbol
backtestlab results export RUN --format xlsx
backtestlab results tearsheet RUN --open
```


## API & dashboard

A FastAPI backend (plugins, instruments, universes, data fetch, backtests, experiments,
leaderboard, pattern scans) and a Streamlit dashboard on top of it. Long work (fetch,
backtest, experiment, pattern scan) returns `202` plus a job; poll `GET /jobs/{id}`.
OpenAPI docs are at `/docs`.

```bash
uv sync --extra dashboard
backtestlab api serve                 # http://127.0.0.1:8000  (docs at /docs)
backtestlab dashboard serve           # http://localhost:8501
```

Pages: **Data** (Kite status, fetch/update, quality report), **Backtest** (strategy form
generated from the plugin's param schema, universe by industry / index / sector / list /
symbols / segment, timeframes, dates, costs, sizing), **Results** (KPIs, equity + drawdown,
trades coloured SUCCESS / FAILURE, candlestick with indicators, entries/exits and patterns),
**Leaderboard** (strategy x industry x timeframe heatmap) and **Patterns**.

Settings: `API_JOB_MODE` (`process` default, `thread` for tests), `API_WORKERS` (default 2),
`API_CORS_ORIGINS`. For Kite login from the dashboard, set the app's redirect URL to
`http://127.0.0.1:8000/kite/callback`. Job state lives in `DATA_DIR/jobs/`; jobs left running
by a dead API process show as `INTERRUPTED`.
