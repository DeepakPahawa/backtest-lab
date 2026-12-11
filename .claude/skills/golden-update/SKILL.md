---
name: golden-update
description: Regenerate golden regression files after an intended change to an engine rule, cost, indicator, pattern or sample strategy, and explain every moved number.
disable-model-invocation: true
---
Regenerate goldens deliberately. Reason for the change (from the user): $ARGUMENTS

1. `uv run pytest backtestlab/tests/golden -q 2>&1 | tail -30` — record which goldens fail now.
   If nothing fails, stop: nothing to update.
2. Confirm the failures match the intended change (e.g. a cost change should move charges/PnL,
   not trade entry dates). If unrelated goldens fail, stop and report — that is a bug.
3. `UPDATE_GOLDEN=1 uv run pytest backtestlab/tests/golden -q 2>&1 | tail -5`
4. `git diff --stat backtestlab/tests/golden/data` then, per file, summarise the diff compactly:
   `git diff -U0 backtestlab/tests/golden/data/<f>.json | head -60` — trade count changes,
   summary metric before→after, first changed trade.
5. Run `uv run pytest backtestlab/tests/golden -q` again: must pass, and
   `test_goldens_are_not_empty` must hold.
6. Report a table: file | what moved | why it is expected. Do not commit.
