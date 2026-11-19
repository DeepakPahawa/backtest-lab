# BacktestLab

Modular backtesting platform for Indian markets (NSE/BSE equities, NFO futures & options),
using Zerodha Kite Connect historical data.

## Setup

```bash
uv sync
cp .env.example .env   # fill in Kite credentials
uv run pre-commit install
uv run pytest
uv run backtestlab plugins list
```

## Layout

| Package | Role |
|---|---|
| `core/` | Domain models, enums, plugin interfaces, registry (no Kite/DB/web deps) |
| `data/` | Kite client, fetchers, Parquet store, resampler, universe, sector map |
| `indicators/`, `patterns/`, `strategies/` | Plugins, auto-discovered by the registry |
| `engine/` | Backtest loop, broker sim, cost models, sizing |
| `results/` | Persistence, metrics, success-rate analytics |
| `api/`, `cli/`, `dashboard/` | FastAPI, Typer, Streamlit |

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
- **Universes**: bundled NIFTY50 snapshot; refresh with `backtestlab data universe sync NIFTY50`.
- **Corporate actions**: `backtestlab data adjust actions.csv` back-adjusts stored series for
  splits/bonuses (`exchange,symbol,ex_date,action,ratio`), each action applied once.
- Read data back through the `store` data source: `registry.data_sources.create("store")`.
