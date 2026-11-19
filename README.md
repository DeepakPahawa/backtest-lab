# BacktestLab

Modular backtesting platform for Indian markets (NSE/BSE equities, NFO futures & options),
using Zerodha Kite Connect historical data.

## Setup

```bash
uv sync
cp .env.example .env   # fill in Kite credentials
uv run pytest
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

## Adding a strategy

Add one file to `backtestlab/strategies/` with a class decorated by
`@strategies.register("my_name")`. No engine changes are needed.
