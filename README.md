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
