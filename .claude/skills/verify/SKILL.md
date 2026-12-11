---
name: verify
description: Check the current changes in backtest-lab — lint, types, the matching tests, goldens when numbers can move — and report only failures. Use before saying a change is done, or when the user says verify, check, or run the tests.
argument-hint: "[files or 'full']"
context: fork
agent: test-runner
---
Verify these changes: $ARGUMENTS

If no files were given, use `git diff --name-only HEAD` plus `git ls-files --others
--exclude-standard`, keeping only `*.py` under `backtestlab/` and `scripts/`. Apply your staged
procedure (lint → mypy → matching tests → goldens when engine/indicators/patterns/strategies/
sdk/costs changed; `make check` only if the argument is `full`). Return your standard report.
