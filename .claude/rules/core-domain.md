---
paths:
  - "backtestlab/core/**"
---
# core/ — the domain layer

- No imports of kiteconnect, sqlalchemy, alembic, duckdb, fastapi, starlette, streamlit,
  typer, requests, httpx, pydantic_settings, or `backtestlab.{data,engine,results,api,cli,
  dashboard,settings}` (`tests/test_architecture.py`).
- mypy `strict = true` here: full annotations, no `Any` leaks, no untyped defs.
- Changes to interfaces/models ripple to every plugin — grep usages before changing a signature.
