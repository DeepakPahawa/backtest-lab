---
name: add-plugin
description: Add a new strategy (Python or YAML rules), indicator, pattern detector or data source to backtest-lab the project's way — scaffold, register, params model, test, golden. Use when the user asks to create, build or add any of these.
argument-hint: "<strategy|yaml-strategy|indicator|pattern|data-source> <name> [idea]"
---
Add a plugin: $ARGUMENTS

1. Read only the matching guide: `docs/add-a-strategy.md`, `docs/add-an-indicator.md`,
   `docs/add-a-pattern.md` or `docs/add-a-data-source.md`. For a YAML rule strategy, copy the
   shape of `backtestlab/strategies/etf_ema_rsi_trend.yaml` and read `docs/strategies.md`
   "rules" only.
2. Scaffold instead of hand-writing:
   - Python strategy: `uv run backtestlab strategy new <name>` (writes strategy, test, run config).
   - YAML strategy: `uv run backtestlab strategy new <name> --rules`.
   - Others: copy the closest sibling in the package (e.g. `indicators/ema.py`, `patterns/reversals.py`).
3. Implement: `@register_*("<name>")`, pydantic `params_model` with `param(..., ge, le, step,
   description)`, `version = "0.1.0"`, one-line class docstring. Strategies decide in `on_bar`
   from `ctx` only and declare indicators in `required_indicators()`; exits via `exits()`.
4. Validate: `uv run backtestlab strategy validate <name>` (strategies), then hand the new files
   to the `test-runner` agent.
5. Prove no lookahead: add a truncation test like `tests/strategies/test_samples.py`, and send
   the diff to the `lookahead-auditor` agent.
6. Sample/built-in strategy that should be pinned: add to `STRATEGIES` in
   `backtestlab/tests/golden/test_golden.py`, then tell the user to run `/golden-update`.
7. Report: files added, params, how to run it (`uv run backtestlab strategy run <name> <SYM> --from ...`).
