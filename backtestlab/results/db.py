"""Results database connection and migrations. The schema is brought to the latest Alembic
revision the first time a database is opened, so there is no separate setup step."""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine, create_engine, event

if TYPE_CHECKING:
    from alembic.config import Config

MIGRATIONS = Path(__file__).parent / "migrations"


def _quiet() -> None:
    """Alembic logs at INFO while importing; migrations should run silently inside commands.
    Called before alembic is first imported."""
    logging.getLogger("alembic").setLevel(logging.WARNING)


def alembic_config() -> Config:
    _quiet()
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    return cfg


def _scrub(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub(v) for v in value]
    return value


def json_dumps(value: Any) -> str:
    """JSON for JSON columns: NaN / infinity become ``null``. Python's json writes ``NaN``,
    which SQLite stores but PostgreSQL's JSON type rejects, so both databases get valid JSON."""
    return json.dumps(_scrub(value), default=str, allow_nan=False)


def make_engine(url: str) -> Engine:
    """SQLAlchemy engine; for SQLite, creates the parent folder and enforces foreign keys."""
    if url.startswith("sqlite:///") and url != "sqlite:///:memory:":
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, json_serializer=json_dumps)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn: Any, _record: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys = ON")
            cur.close()

    return engine


def current_revision(engine: Engine) -> str | None:
    _quiet()
    from alembic.runtime.migration import MigrationContext

    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def head_revision() -> str | None:
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def upgrade(engine: Engine, revision: str = "head") -> None:
    """Migrate the database to ``revision`` (no-op when already there)."""
    if revision == "head" and current_revision(engine) == head_revision():
        return
    from alembic import command

    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)
