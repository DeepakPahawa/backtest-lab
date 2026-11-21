"""SQLite metadata database: instrument master (with lot/tick size history), sector map and
index membership snapshots, interval limits, fetch jobs, series metadata and data-quality
reports. Candles themselves live in Parquet (see ``store.py``).

Uses the standard-library ``sqlite3`` so the data layer needs no ORM. One connection per
:class:`MetaDB`; every write runs in a transaction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DEFAULT_INTERVAL_LIMITS: dict[str, int] = {
    "minute": 60,
    "3minute": 100,
    "5minute": 100,
    "10minute": 100,
    "15minute": 200,
    "30minute": 200,
    "60minute": 400,
    "day": 2000,
}
"""Kite's max days per historical request, by interval. Seeded into ``interval_limits`` once;
edit them with ``backtestlab data limits --set INTERVAL=DAYS`` when Kite changes them."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS instruments (
    instrument_token INTEGER NOT NULL,
    exchange_token   INTEGER,
    exchange         TEXT NOT NULL,
    tradingsymbol    TEXT NOT NULL,
    name             TEXT,
    kite_segment     TEXT,
    instrument_type  TEXT,
    segment          TEXT NOT NULL,
    expiry           TEXT,
    strike           REAL,
    option_type      TEXT,
    lot_size         INTEGER NOT NULL,
    tick_size        REAL NOT NULL,
    underlying       TEXT,
    first_seen       TEXT NOT NULL,
    as_of            TEXT NOT NULL,
    PRIMARY KEY (exchange, tradingsymbol, instrument_token)
);
CREATE INDEX IF NOT EXISTS ix_instruments_token ON instruments (instrument_token);
CREATE INDEX IF NOT EXISTS ix_instruments_asof ON instruments (exchange, as_of);
CREATE INDEX IF NOT EXISTS ix_instruments_underlying ON instruments (underlying, segment, expiry);

CREATE TABLE IF NOT EXISTS instrument_syncs (
    exchange   TEXT NOT NULL,
    as_of      TEXT NOT NULL,
    rows       INTEGER NOT NULL,
    synced_at  TEXT NOT NULL,
    PRIMARY KEY (exchange, as_of)
);

CREATE TABLE IF NOT EXISTS instrument_attr_history (
    exchange          TEXT NOT NULL,
    tradingsymbol     TEXT NOT NULL,
    instrument_token  INTEGER NOT NULL,
    valid_from        TEXT NOT NULL,
    lot_size          INTEGER NOT NULL,
    tick_size         REAL NOT NULL,
    PRIMARY KEY (exchange, tradingsymbol, instrument_token, valid_from)
);

CREATE TABLE IF NOT EXISTS sector_map (
    symbol        TEXT NOT NULL,
    isin          TEXT,
    company       TEXT,
    industry      TEXT,
    sector        TEXT,
    macro_sector  TEXT,
    source        TEXT NOT NULL,
    as_of         TEXT NOT NULL,
    PRIMARY KEY (symbol, source, as_of)
);
CREATE INDEX IF NOT EXISTS ix_sector_map_industry ON sector_map (industry);

CREATE TABLE IF NOT EXISTS index_snapshots (
    index_key   TEXT NOT NULL,
    index_name  TEXT NOT NULL,
    as_of       TEXT NOT NULL,
    source      TEXT NOT NULL,
    members     INTEGER NOT NULL,
    loaded_at   TEXT NOT NULL,
    PRIMARY KEY (index_key, as_of)
);

CREATE TABLE IF NOT EXISTS index_membership (
    index_key  TEXT NOT NULL,
    as_of      TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    isin       TEXT,
    PRIMARY KEY (index_key, as_of, symbol)
);

CREATE TABLE IF NOT EXISTS interval_limits (
    interval    TEXT PRIMARY KEY,
    max_days    INTEGER NOT NULL CHECK (max_days > 0),
    updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS series (
    key              TEXT NOT NULL,
    timeframe        TEXT NOT NULL,
    instrument_json  TEXT NOT NULL,
    source           TEXT NOT NULL,
    continuous       INTEGER NOT NULL DEFAULT 0,
    adjustment       TEXT NOT NULL DEFAULT 'vendor',
    applied_actions  TEXT NOT NULL DEFAULT '[]',
    requested_from   TEXT,
    first_ts         TEXT,
    last_ts          TEXT,
    rows             INTEGER NOT NULL DEFAULT 0,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (key, timeframe)
);

CREATE TABLE IF NOT EXISTS resampled_series (
    key           TEXT NOT NULL,
    timeframe     TEXT NOT NULL,
    base_timeframe TEXT NOT NULL,
    fingerprint   TEXT NOT NULL,
    rows          INTEGER NOT NULL,
    built_at      TEXT NOT NULL,
    PRIMARY KEY (key, timeframe)
);

CREATE TABLE IF NOT EXISTS fetch_jobs (
    job_id      TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    status      TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS fetch_tasks (
    job_id           TEXT NOT NULL REFERENCES fetch_jobs (job_id),
    seq              INTEGER NOT NULL,
    instrument_json  TEXT NOT NULL,
    timeframe        TEXT NOT NULL,
    start            TEXT NOT NULL,
    end              TEXT NOT NULL,
    continuous       INTEGER NOT NULL DEFAULT 0,
    status           TEXT NOT NULL DEFAULT 'pending',
    done_until       TEXT,
    rows             INTEGER NOT NULL DEFAULT 0,
    error            TEXT,
    PRIMARY KEY (job_id, seq)
);

CREATE TABLE IF NOT EXISTS data_quality (
    run_id      TEXT NOT NULL,
    checked_at  TEXT NOT NULL,
    key         TEXT NOT NULL,
    timeframe   TEXT NOT NULL,
    check_name  TEXT NOT NULL,
    severity    TEXT NOT NULL,
    count       INTEGER NOT NULL,
    sample      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (run_id, key, timeframe, check_name)
);
"""


class MetaDB:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._seed_limits()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.conn:
            yield self.conn

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- interval limits

    def _seed_limits(self) -> None:
        with self.tx() as c:
            c.executemany(
                "INSERT OR IGNORE INTO interval_limits (interval, max_days) VALUES (?, ?)",
                DEFAULT_INTERVAL_LIMITS.items(),
            )

    def interval_limits(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT interval, max_days FROM interval_limits").fetchall()
        return {r["interval"]: int(r["max_days"]) for r in rows}

    def max_days(self, interval: str) -> int:
        row = self.conn.execute(
            "SELECT max_days FROM interval_limits WHERE interval = ?", (interval,)
        ).fetchone()
        if row is None:
            raise KeyError(f"No request limit configured for Kite interval {interval!r}")
        return int(row["max_days"])

    def set_max_days(self, interval: str, days: int) -> None:
        if days <= 0:
            raise ValueError("max_days must be positive")
        with self.tx() as c:
            c.execute(
                "INSERT INTO interval_limits (interval, max_days, updated_at) "
                "VALUES (?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT (interval) DO UPDATE SET max_days = excluded.max_days, "
                "updated_at = excluded.updated_at",
                (interval, days),
            )
