---
paths:
  - "backtestlab/engine/**"
  - "backtestlab/strategies/**"
  - "backtestlab/indicators/**"
  - "backtestlab/patterns/**"
  - "backtestlab/sdk/**"
  - "backtestlab/services/btst.py"
  - "backtestlab/services/etf_topn.py"
  - "backtestlab/services/pool_sim.py"
  - "backtestlab/experiments/**"
---
# Simulation correctness (these files move backtest numbers)

- Any value used for a decision at bar `t` must be computable from bars `<= t`. Watch for:
  `shift(-n)`, `.iloc[i+1]` in signal code, `rolling(..., center=True)`, `bfill`, whole-series
  `max()/min()/mean()/rank()` normalisation, ranks/universes computed on future data, using
  today's `close` while filling at today's `open`.
- Signal on close → fill at next open. Exits (stop/target) check the bar's high/low in a
  documented order; keep it.
- Indicators are vectorised and cached; verify warm-up (`NaN` until `length` bars), never fill
  warm-up NaNs with future values.
- Costs: Zerodha charges come from the dated rates file — don't hardcode rates.
- If a number in `tests/golden/data/*.json` will move, say so up front; after the change run
  `make golden` and explain each diff before anyone runs `/golden-update`.
- Strategy behaviour change → bump its `version`. New sample strategy → add to `STRATEGIES` in
  `tests/golden/test_golden.py`.
- For a non-trivial change here, delegate a review to the `lookahead-auditor` agent.
