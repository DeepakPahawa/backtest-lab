---
paths:
  - "backtestlab/live/**"
  - "backtestlab/services/live.py"
  - "backtestlab/cli/live_cmds.py"
  - "backtestlab/api/routes/live.py"
  - "backtestlab/dashboard/views/live.py"
  - "backtestlab/data/kite_*.py"
  - "backtestlab/scheduler/**"
---
# Live trading — real money, real orders

- Read `docs/live-trading.md` "Safety controls" before changing anything here.
- Keep the risk-gate order in `live/risk.py`; never weaken a check, cap, the kill switch,
  idempotency (one order per day/strategy/symbol, DB unique constraint) or the audit trail.
- Order placement is never retried blindly; unknown outcomes are resolved by order tag lookup.
- Tests use the fake broker only. `KiteBroker` has never been exercised against real Kite —
  say so when claiming something works.
- Never run `backtestlab live run` (without `--dry-run`), `live arm`, `live kill`,
  `kite login`, or anything that talks to Kite. The bash guard hook blocks them.
- Changes here must be reviewed by the `live-safety-reviewer` agent before you call them done.
