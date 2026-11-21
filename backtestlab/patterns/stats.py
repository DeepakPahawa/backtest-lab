"""Pattern statistics: the forward outcome of every detected pattern, stored for success rates.

:func:`evaluate_outcome` labels one event by what happened AFTER it (this is labelling, not
detection, so it deliberately looks forward). Walking the ``horizon`` bars after the
confirmation bar:

* ``success`` - the target was reached before the invalidation price;
* ``failure`` - the invalidation price was reached first (a bar that touches both counts as a
  failure, since the order inside a bar is unknown);
* ``expired`` - neither within ``horizon`` bars;
* ``open``    - fewer than ``horizon`` bars exist yet and neither was hit (re-scan later);
* ``n/a``     - the event has no direction / target / invalidation (e.g. doji).

:class:`PatternStore` keeps every event with its outcome in the metadata SQLite database
(table ``pattern_events``), one row per (instrument, timeframe, pattern, confirmation bar,
start); re-scanning updates the row, so ``open`` outcomes resolve as data arrives.
:meth:`PatternStore.stats` gives success rates grouped by pattern / timeframe / industry /
sector / direction. The success rate is ``success / (success + failure + expired)``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd

from backtestlab.core.enums import Side
from backtestlab.core.interfaces import PatternEvent
from backtestlab.data.db import MetaDB
from backtestlab.data.timeutil import now_ist


class Outcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    EXPIRED = "expired"
    OPEN = "open"
    NA = "n/a"


@dataclass(frozen=True, slots=True)
class OutcomeResult:
    outcome: Outcome
    horizon: int
    bars: int | None = None
    """Bars from confirmation to the outcome (``None`` for open / n/a)."""
    resolved_at: pd.Timestamp | None = None
    mfe_pct: float | None = None
    """Maximum favourable excursion from the confirmation close, % (over the bars seen)."""
    mae_pct: float | None = None
    """Maximum adverse excursion, % (positive number)."""


def evaluate_outcome(bars: pd.DataFrame, event: PatternEvent, horizon: int = 20) -> OutcomeResult:
    """Did price reach ``event.target`` before ``event.invalidation`` within ``horizon`` bars?"""
    if event.direction is None or event.target is None or event.invalidation is None:
        return OutcomeResult(Outcome.NA, horizon)
    idx = pd.DatetimeIndex(bars.index)
    ts = pd.Timestamp(event.timestamp)
    i = int(idx.searchsorted(ts))
    if i >= len(idx) or idx[i] != ts:
        raise ValueError(f"event bar {ts} is not in the bars")
    entry = float(bars["close"].iloc[i])
    after = bars.iloc[i + 1 : i + 1 + horizon]
    high = after["high"].to_numpy(dtype=float)
    low = after["low"].to_numpy(dtype=float)
    long = event.direction is Side.LONG
    fav = (high.max() - entry) if long else (entry - low.min()) if len(after) else 0.0
    adv = (entry - low.min()) if long else (high.max() - entry) if len(after) else 0.0
    mfe = round(float(fav) / entry * 100, 3) if len(after) and entry else None
    mae = round(max(float(adv), 0.0) / entry * 100, 3) if len(after) and entry else None
    for k in range(len(after)):
        hit_target = high[k] >= event.target if long else low[k] <= event.target
        hit_stop = low[k] <= event.invalidation if long else high[k] >= event.invalidation
        if hit_stop or hit_target:
            outcome = Outcome.FAILURE if hit_stop else Outcome.SUCCESS
            return OutcomeResult(outcome, horizon, k + 1, after.index[k], mfe, mae)
    if len(after) < horizon:
        return OutcomeResult(Outcome.OPEN, horizon, None, None, mfe, mae)
    return OutcomeResult(Outcome.EXPIRED, horizon, horizon, after.index[-1], mfe, mae)


# --------------------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS pattern_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_key  TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    timeframe       TEXT NOT NULL,
    pattern         TEXT NOT NULL,
    detector        TEXT NOT NULL,
    kind            TEXT NOT NULL,
    direction       TEXT,
    start           TEXT,
    end_at          TEXT,
    confirmed_at    TEXT NOT NULL,
    level           REAL,
    target          REAL,
    invalidation    REAL,
    confidence      REAL NOT NULL,
    industry        TEXT,
    sector          TEXT,
    outcome         TEXT NOT NULL,
    horizon         INTEGER NOT NULL,
    outcome_bars    INTEGER,
    outcome_at      TEXT,
    mfe_pct         REAL,
    mae_pct         REAL,
    params          TEXT NOT NULL,
    event           TEXT NOT NULL,
    scanned_at      TEXT NOT NULL,
    UNIQUE (instrument_key, timeframe, pattern, confirmed_at, start)
);
CREATE INDEX IF NOT EXISTS ix_pattern_events_lookup
    ON pattern_events (pattern, timeframe, industry);
"""

GROUPABLE = ("pattern", "timeframe", "industry", "sector", "direction", "kind", "symbol")


@dataclass(frozen=True)
class PatternRecord:
    """One stored pattern with where it was found and how it played out."""

    instrument_key: str
    symbol: str
    timeframe: str
    detector: str
    kind: str
    event: PatternEvent
    outcome: OutcomeResult
    params: dict[str, Any]
    industry: str | None = None
    sector: str | None = None
    id: int | None = None

    @property
    def pattern(self) -> str:
        return self.event.pattern


def _iso(v: datetime | pd.Timestamp | None) -> str | None:
    return None if v is None else pd.Timestamp(v).isoformat()


class PatternStore:
    def __init__(self, db: MetaDB) -> None:
        self.db = db
        self.db.conn.executescript(SCHEMA)

    def save(self, records: Iterable[PatternRecord]) -> list[int]:
        """Insert or update records; returns their row ids in order."""
        ids: list[int] = []
        now = now_ist().isoformat()
        with self.db.tx() as conn:
            for r in records:
                e, o = r.event, r.outcome
                row = {
                    "instrument_key": r.instrument_key,
                    "symbol": r.symbol,
                    "timeframe": r.timeframe,
                    "pattern": e.pattern,
                    "detector": r.detector,
                    "kind": r.kind,
                    "direction": e.direction.value if e.direction else None,
                    "start": _iso(e.start) or "",
                    "end_at": _iso(e.end),
                    "confirmed_at": _iso(e.timestamp),
                    "level": e.level,
                    "target": e.target,
                    "invalidation": e.invalidation,
                    "confidence": e.confidence,
                    "industry": r.industry,
                    "sector": r.sector,
                    "outcome": o.outcome.value,
                    "horizon": o.horizon,
                    "outcome_bars": o.bars,
                    "outcome_at": _iso(o.resolved_at),
                    "mfe_pct": o.mfe_pct,
                    "mae_pct": o.mae_pct,
                    "params": json.dumps(r.params, sort_keys=True, default=str),
                    "event": e.model_dump_json(),
                    "scanned_at": now,
                }
                cols = ", ".join(row)
                marks = ", ".join(f":{k}" for k in row)
                keys = ("instrument_key", "timeframe", "pattern", "confirmed_at", "start")
                updates = ", ".join(f"{k} = excluded.{k}" for k in row if k not in keys)
                conn.execute(
                    f"INSERT INTO pattern_events ({cols}) VALUES ({marks}) "
                    f"ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {updates}",
                    row,
                )
                found = conn.execute(
                    "SELECT id FROM pattern_events WHERE instrument_key = ? AND timeframe = ? "
                    "AND pattern = ? AND confirmed_at = ? AND start = ?",
                    [row[k] for k in keys],
                ).fetchone()
                ids.append(int(found["id"]))
        return ids

    def get(self, record_id: int) -> PatternRecord | None:
        row = self.db.conn.execute(
            "SELECT * FROM pattern_events WHERE id = ?", (record_id,)
        ).fetchone()
        return _record(row) if row else None

    def query(
        self,
        *,
        patterns: Sequence[str] = (),
        timeframe: str | None = None,
        symbols: Sequence[str] = (),
        since: datetime | None = None,
        limit: int | None = None,
    ) -> list[PatternRecord]:
        sql, args = "SELECT * FROM pattern_events WHERE 1=1", []
        if patterns:
            sql += f" AND pattern IN ({','.join('?' * len(patterns))})"
            args += list(patterns)
        if timeframe:
            sql += " AND timeframe = ?"
            args.append(timeframe)
        if symbols:
            sql += f" AND symbol IN ({','.join('?' * len(symbols))})"
            args += [s.upper() for s in symbols]
        if since:
            sql += " AND confirmed_at >= ?"
            args.append(pd.Timestamp(since).isoformat())
        sql += " ORDER BY confirmed_at, symbol, pattern"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [_record(r) for r in self.db.conn.execute(sql, args).fetchall()]

    def stats(
        self,
        by: Sequence[str] = ("pattern", "timeframe"),
        *,
        patterns: Sequence[str] = (),
        timeframe: str | None = None,
        industry: str | None = None,
    ) -> pd.DataFrame:
        """Counts per outcome and success rate, grouped by ``by`` (see ``GROUPABLE``)."""
        bad = [b for b in by if b not in GROUPABLE]
        if bad:
            raise ValueError(f"cannot group by {bad}; choose from {', '.join(GROUPABLE)}")
        sql, args = "SELECT * FROM pattern_events WHERE outcome != 'n/a'", []
        if patterns:
            sql += f" AND pattern IN ({','.join('?' * len(patterns))})"
            args += list(patterns)
        if timeframe:
            sql += " AND timeframe = ?"
            args.append(timeframe)
        if industry:
            sql += " AND industry = ?"
            args.append(industry)
        df = pd.read_sql_query(sql, self.db.conn, params=args)
        cols = [*by, "n", "success", "failure", "expired", "open", "success_rate", "avg_bars"]
        if df.empty:
            return pd.DataFrame(columns=cols)
        df[list(by)] = df[list(by)].fillna("(unknown)")
        for o in ("success", "failure", "expired", "open"):
            df[o] = (df["outcome"] == o).astype(int)
        g = df.groupby(list(by), dropna=False)
        out = g[["success", "failure", "expired", "open"]].sum()
        out.insert(0, "n", g.size())
        resolved = out["success"] + out["failure"] + out["expired"]
        out["success_rate"] = np.where(
            resolved > 0, out["success"] / resolved.clip(lower=1), np.nan
        )
        wins = df[df["outcome"] == "success"].groupby(list(by))["outcome_bars"].mean()
        out["avg_bars"] = wins.reindex(out.index)
        return out.reset_index()[cols].sort_values(list(by)).reset_index(drop=True)


def _record(row: Any) -> PatternRecord:
    o = OutcomeResult(
        Outcome(row["outcome"]),
        int(row["horizon"]),
        row["outcome_bars"],
        pd.Timestamp(row["outcome_at"]) if row["outcome_at"] else None,
        row["mfe_pct"],
        row["mae_pct"],
    )
    return PatternRecord(
        instrument_key=row["instrument_key"],
        symbol=row["symbol"],
        timeframe=row["timeframe"],
        detector=row["detector"],
        kind=row["kind"],
        event=PatternEvent.model_validate_json(row["event"]),
        outcome=o,
        params=json.loads(row["params"]),
        industry=row["industry"],
        sector=row["sector"],
        id=int(row["id"]),
    )


__all__ = [
    "GROUPABLE",
    "Outcome",
    "OutcomeResult",
    "PatternRecord",
    "PatternStore",
    "evaluate_outcome",
]
