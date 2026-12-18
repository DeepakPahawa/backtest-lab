# Backtest Lab

Backtesting platform for Indian markets (NSE/BSE/NFO) on Zerodha Kite data, plus live ETF
trading through Kite. Python 3.12, `uv`, pandas/numpy, DuckDB+Parquet, SQLAlchemy, FastAPI,
Typer, Streamlit, and a React + Vite + TS app in `frontend/`. Deep docs live in `docs/` — read the one you need, don't guess.

## Commands (always via `uv run`, never bare `python`/`pip`)

| Need | Command |
|---|---|
| One test file / test | `uv run pytest backtestlab/tests/<path>::<name> -q` |
| Lint + format one file | `uv run ruff check --fix <f> && uv run ruff format <f>` (a hook does this on every edit) |
| Types | `uv run mypy <files>` (whole pkg: `make typecheck`) |
| Full local gate | `make check` (lint, mypy, ~900 tests, ~40 s) — CI is `make ci` (+ coverage floor 85% on core/engine/indicators/patterns) |
| Golden regression | `make golden`; regenerate only via `/golden-update` |
| Demo data | `uv run backtestlab sample load` (synthetic, no network) |
| Real data / cross-check | `market-data-fetcher` agent; `uv run python scripts/vendor_history.py validate --symbols X` |
| Frontend gate | `make web-check` (tsc, oxlint, prettier, vitest); both: `make check-all` |
| API → TS types | `make api-types` after any route change (snapshot test enforces it) |
| Dev servers | `.claude/launch.json`: `api` (:8000), `web` React (:5173), `dashboard` Streamlit (:8501) |

Run the narrowest check first; `make check` only before declaring a multi-file change done.

## Layers (enforced by `tests/test_architecture.py`)

`core/` (domain, mypy strict, no infra imports) → `data/` (Kite, Parquet, SQLite) →
`indicators/ patterns/ strategies/ sdk/` (pure plugins) → `engine/` (bar-by-bar sim, no DB/Kite)
→ `results/ experiments/` → `services/` (one function per use case) → `api/ cli/ dashboard/`
(thin shells that call services) → `frontend/` (React, talks only to the API). `live/` = real-money trading. Map: `docs/architecture.md`.

## Invariants — breaking one is a bug even if tests pass

1. **No lookahead.** Signals use bars up to the current *closed* bar; fills at the next bar's
   open; higher timeframes visible only after `bar_end`. Applies to custom simulators in
   `services/` (btst, etf_topn, pool_sim) too, not just `engine/`.
2. **Time** is Asia/Kolkata, tz-aware (ruff `DTZ` on). Bars are labelled by their *open*.
3. **Golden files** pin every number. A moved number = intended change + `/golden-update` +
   reviewed diff, never a silent regen. Bump a strategy's `version` when behaviour changes.
4. **Plugins** register with `@register_*` and have a pydantic `params_model`; the dashboard and
   optimiser read it — no extra wiring.
5. **Tests** use synthetic data only: no network, no Kite, no real `data_store/`.
6. **Never** run order-placing or account-changing commands (`backtestlab live run` without
   `--dry-run`, `live arm`, `live kill`, `kite login`). Never read `.env` or Kite session files.

## Conventions

- Line length 100, ruff rules in `pyproject.toml`; `from __future__ import annotations`.
- Module docstring states the rules of the thing (see `services/etf_topn.py`).
- Timeframes are 1H/4H/1D/1W/1M only.
- Commit only when asked; end messages with the attribution line the session gives.

## Harness map

Rules `.claude/rules/` (auto-load by path) · Agents `.claude/agents/` · Skills
`.claude/skills/` · Hooks `.claude/hooks/` wired in `.claude/settings.json`. Overview:
`.claude/HARNESS.md`.
