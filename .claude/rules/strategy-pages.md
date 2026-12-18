---
paths:
  - "frontend/src/pages/*TrendPlan*.tsx"
  - "backtestlab/services/*trend_plan*.py"
  - "backtestlab/services/trend_options.py"
  - "backtestlab/api/routes/*trend_plan*.py"
  - "backtestlab/dashboard/views/*trend_plan*.py"
---
# Strategy pages: always customisable (strategy + period)

Every page that runs a strategy on a group of instruments (ETF Trend Plan, Stock Trend Plan and
any future one) must let the user choose, never hard-code:

1. **Strategy**: any saved strategy that gives a buy signal (`entry_long`, daily), with its own
   parameters edited on the page. The default is the page's usual strategy, never the only one.
2. **Period**: an optional **From year** and **To year**. Blank means all stored data; the
   dropdown lists only years the stored data covers (read from the API, not typed in).
3. **Instruments**: ETFs / stocks / sectors the user picks (and presets), as today.

How, so it stays one pattern:
- Service request extends `StrategyChoice` (`services/trend_options.py`): `strategy`,
  `strategy_params`, `start_year`, `end_year` (+ exact `start` / `end`). Build the strategy with
  `build_strategy()`, resolve the period with `window()`, and key any cache on
  `(strategy, params_key(strategy_params))`.
- Indicators are computed on the full stored history and only the simulated sessions are cut to
  the period, so a late start has warmed-up indicators and no lookahead (invariant 1).
- Route `GET /<page>/options` returns `trend_options.options(...)` (strategies + data years).
- React: `useTrendOptions('<page>')` + `<TrendOptions>` (`components/TrendOptions.tsx`) in the
  Settings card, spread `choice` into the request. Streamlit: strategy selectbox + From / To.
- Tests: the request accepts all four fields, and the default run is unchanged
  (`tests/test_trend_options.py` is the template).
- Fund rules (slots, market filter, charges) stay the page's own. **ETF Trend Plan**: the
  strategy supplies the signal and the page picks the +target % (blank = the strategy's
  `target_pct`). **Stock Trend Plan**: the page passes no target; the strategy supplies the signal
  *and every exit* (stop, trailing stop, target, rule exit, time exit) through
  `services/trend_exits.py`. Never add a sell-at-% box to the stock page.
