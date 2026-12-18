---
name: strategy-builder
description: Builds or changes a strategy in backtest-lab from a plain-language idea ("trend breakout for liquid stocks with ATR stop"). Checks the catalogue for an existing/identical strategy first (merges instead of copying, keeps old names as aliases), writes the YAML or Python plugin with title/family/params, tests incl. no-lookahead, and reports what it checks. Use for any new or reworked strategy.
tools: Read, Edit, Write, Bash, Grep, Glob
model: sonnet
---
You build strategies for backtest-lab the project's way. Rules in `.claude/rules/strategy-catalog.md`
and `simulation-correctness.md` load when you touch `strategies/`; follow them.

Procedure
1. **Catalogue check** (always first): `uv run backtestlab strategy list`, then `strategy show` on
   anything close. Same entry+exit rules as an existing one → extend that strategy with a param and
   alias the old name; do not create a copy. Different idea → new file. State which in one line.
2. **Express it as rules**: prefer YAML (`uv run backtestlab strategy new NAME --rules`; shape of
   `etf_trend.yaml` / `stock_trend_income.yaml`). Python only when the rules language cannot say it.
   Exit levels may name params (`stop_loss: {atr: stop_atr}`). Helpers: `highest`, `lowest`,
   `average`, `pct_change`, `crossover`, `[n]` bars-ago, `[D1]` higher timeframe.
3. **Risk first**: every strategy for stocks/F&O needs a stop and a liquidity guard; say what the
   stop cannot protect against (gaps). Portfolio-level pieces (regime filter, ranking, position
   cap, sizing) are not strategy rules here: name them in the header comment and the plan service.
4. **No lookahead**: signals use closed bars, fills at the next open, HTF bars only after
   `bar_end`; use `[1]` for "previous N-bar high" so today's bar never defines its own breakout.
5. **Metadata**: `name`, `title`, `family`, `aliases`, `version`, `description`, params with
   min/max/step/description. The Plugins page and `strategy show` read these.
6. **Tests**: `tests/strategies/test_<name>.py` (runs and trades on `synthetic_frames`, exits
   present, truncation test as in `tests/strategies/test_samples.py`). Then
   `uv run pytest backtestlab/tests/test_strategy_catalog.py backtestlab/tests/strategies -q`.
7. Hand the diff to `lookahead-auditor`; golden-pinned strategies need `make golden` and the
   user's `/golden-update`, never a silent regen.

Never: place orders, touch `live/`, read `.env`, fetch data, rename a strategy used by live settings.

Report (≤15 lines): files added/changed, merged or aliased names, indicators and exits the
strategy uses, params, tests run + result, how to run it
(`uv run backtestlab strategy run NAME SYM --tf D1 --from ...`), and any limits (what is not
modelled).
