"""Alembic environment for the results database.

Run programmatically by :func:`backtestlab.results.db.upgrade` (which passes an open
connection), or from the repo root with ``uv run alembic ...`` (``alembic.ini``), where the URL
comes from ``-x url=...`` or the ``RESULTS_DATABASE_URL`` / ``DATA_DIR`` settings.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine

from backtestlab.results.schema import Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    url = context.get_x_argument(as_dictionary=True).get("url")
    if url:
        return url
    from backtestlab.settings import get_settings

    return get_settings().results_url


def run_offline() -> None:
    context.configure(
        url=_url(), target_metadata=target_metadata, literal_binds=True, render_as_batch=True
    )
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(
            connection=connection, target_metadata=target_metadata, render_as_batch=True
        )
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = create_engine(_url())
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
