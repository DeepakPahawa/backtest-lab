---
paths:
  - "backtestlab/data/**"
  - "backtestlab/results/**"
---
# data/ and results/

- Everything Asia/Kolkata, tz-aware. Bars labelled by open time; resampled frames carry
  `bar_start`/`bar_end`. NSE calendar (holidays, special sessions) in `data/calendar.py`.
- Candles: Parquet + DuckDB view (`data/store.py`). Metadata: SQLite (`data/db.py`).
  Results: SQLAlchemy, SQLite or Postgres — keep SQL portable to both; schema changes need an
  Alembic migration in `results/migrations/` (Postgres path is CI-only, never run locally).
- Kite calls go through `data/ratelimit.py`; tests never hit Kite.
