---
paths:
  - "backtestlab/strategies/**"
  - "backtestlab/services/plugins.py"
  - "backtestlab/sdk/rules.py"
  - "frontend/src/pages/Plugins.tsx"
---

# Strategy catalogue (one strategy per idea)

- **Check before you add.** `uv run backtestlab strategy list` / `strategy show NAME` first. If an
  existing strategy has the same entry and exit rules, add a **param** to it (an exit level can
  name a param: `exit: {target: {pct: target_pct}}`) instead of a copy. `test_strategy_catalog.py`
  fails on two strategies with the same rules.
- **Merging or renaming**: keep the old name in `aliases: [old_name]` so saved configs, results
  and `LIVE__STRATEGY` still resolve. Aliases are hidden from lists. Never rename a live strategy
  in `settings.py` / `.env.example` without the user: live orders are keyed by the name string.
- **Names** are `<market>_<style>`, snake_case: `etf_trend`, `etf_income`, `stock_trend_income`.
  `trend` = exit when the trend ends; `income` = exit at a profit target / trailing stop. `family`
  is the idea (usually the same as the name); `title` is the human name ("ETF Income").
- Every YAML strategy sets `name`, `title`, `family`, `version`, `description` (starts with the
  title), `timeframe`, `params` with min/max/step/description. Bump `version` when behaviour moves.
- **The Plugins page lists what a strategy checks** (indicators, risk indicators, price inputs,
  entry, exit, stops) by reading the rules, so write them as rules: no hidden logic in code. What
  needs a second instrument or the portfolio (market filter, ranking, position cap) goes in the
  `Stock/ETF Trend Plan` service and is named in the YAML header comment.
- **Stock strategies** (`stock_*`) must declare a stop (`stop_loss` and/or `trailing_stop`), a
  liquidity floor (`average(volume, n) * close > min_turnover`, `close > min_price`), and enter on
  the next bar's open. Stops can gap, so document that sizing (not the stop) caps the loss.
- Tests: `tests/strategies/test_<name>.py` with a truncation (no-lookahead) test; then
  `lookahead-auditor` on the diff.
- The Stock Trend Plan applies a strategy's `exit:` block and `exit_long` itself
  (`services/trend_exits.py`): ATR/pct stops, ATR/pct trailing stops, pct/ATR/rr targets, time
  exit and rule exit are supported; points-based levels, other-timeframe ATR and pattern levels
  are rejected with a 422. Keep stock strategies inside that set.
