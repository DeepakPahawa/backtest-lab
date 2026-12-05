"""Persistence for live trading: switches, signals, orders, positions and the audit trail.

All state lives in the results database (SQLite locally, PostgreSQL in Docker), never in
memory, so the scheduler can restart at any moment and pick up where it left off."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any

from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backtestlab.core.market import IST
from backtestlab.data.timeutil import now_ist
from backtestlab.results.db import make_engine, upgrade
from backtestlab.results.schema import (
    LiveAuditRow,
    LiveOrderRow,
    LivePositionRow,
    LiveSignalRow,
    LiveStateRow,
)

OPEN_ORDER = ("PENDING", "OPEN", "UNKNOWN")
"""Order statuses reconciliation still has to resolve."""


def aware(dt: datetime | None) -> datetime | None:
    """SQLite hands timestamps back naive (they were written as IST wall time)."""
    if dt is None:
        return None
    return dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)


def row_dict(row: Any) -> dict[str, Any]:
    out = {c.name: getattr(row, c.name) for c in row.__table__.columns}
    for k, v in out.items():
        if isinstance(v, datetime):
            out[k] = aware(v).isoformat()  # type: ignore[union-attr]
        elif isinstance(v, date):
            out[k] = v.isoformat()
    return out


class LiveStore:
    def __init__(self, engine: Engine, clock: Callable[[], datetime] = now_ist) -> None:
        self.engine = engine
        self.clock = clock
        self._session = sessionmaker(engine, expire_on_commit=False)

    @classmethod
    def open(cls, url: str, clock: Callable[[], datetime] = now_ist) -> LiveStore:
        engine = make_engine(url)
        upgrade(engine)
        return cls(engine, clock)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._session() as s, s.begin():
            yield s

    # ------------------------------------------------------------------ state switches

    def get_state(self, key: str) -> dict[str, Any] | None:
        with self.session() as s:
            row = s.get(LiveStateRow, key)
            return dict(row.value) if row else None

    def set_state(self, key: str, value: dict[str, Any]) -> None:
        with self.session() as s:
            row = s.get(LiveStateRow, key)
            if row is None:
                s.add(LiveStateRow(key=key, value=value, updated_at=self.clock()))
            else:
                row.value = value
                row.updated_at = self.clock()

    def flag(self, key: str) -> bool:
        return bool((self.get_state(key) or {}).get("on", False))

    # ------------------------------------------------------------------ audit

    def audit(self, event: str, mode: str, symbol: str | None = None, **detail: Any) -> None:
        with self.session() as s:
            s.add(
                LiveAuditRow(at=self.clock(), event=event, mode=mode, symbol=symbol, detail=detail)
            )

    def recent_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.session() as s:
            rows = s.scalars(
                select(LiveAuditRow).order_by(LiveAuditRow.id.desc()).limit(limit)
            ).all()
            return [row_dict(r) for r in rows]

    # ------------------------------------------------------------------ signals

    def save_signal(
        self,
        trade_date: date,
        strategy: str,
        symbol: str,
        *,
        fired: bool,
        price: float | None,
        decision: str,
        reason: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        """One row per (day, strategy, symbol); a rerun the same day overwrites it."""
        with self.session() as s:
            row = s.scalar(
                select(LiveSignalRow).where(
                    LiveSignalRow.trade_date == trade_date,
                    LiveSignalRow.strategy == strategy,
                    LiveSignalRow.symbol == symbol,
                )
            )
            if row is None:
                row = LiveSignalRow(
                    trade_date=trade_date, strategy=strategy, symbol=symbol, created_at=self.clock()
                )
                s.add(row)
            row.fired = fired
            row.price = price
            row.decision = decision
            row.reason = reason
            row.detail = detail or {}
            row.created_at = self.clock()

    def signals(self, since: date | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self.session() as s:
            q = select(LiveSignalRow)
            if since is not None:
                q = q.where(LiveSignalRow.trade_date >= since)
            rows = s.scalars(q.order_by(LiveSignalRow.id.desc()).limit(limit)).all()
            return [row_dict(r) for r in rows]

    # ------------------------------------------------------------------ orders

    def create_order(self, **fields: Any) -> LiveOrderRow | None:
        """Insert a new PENDING order; ``None`` when one already exists for that day, strategy
        and symbol (the unique constraint is the idempotency guard). An earlier ``FAILED``
        attempt (never reached the broker, e.g. an expired session) is reused instead."""
        now = self.clock()
        try:
            with self.session() as s:
                row = LiveOrderRow(
                    status="PENDING", filled_qty=0, message="", created_at=now, updated_at=now
                )
                for k, v in fields.items():
                    setattr(row, k, v)
                s.add(row)
            return row
        except IntegrityError:
            pass
        with self.session() as s:
            old = s.scalar(
                select(LiveOrderRow).where(
                    LiveOrderRow.trade_date == fields["trade_date"],
                    LiveOrderRow.strategy == fields["strategy"],
                    LiveOrderRow.symbol == fields["symbol"],
                )
            )
            if old is None or old.status != "FAILED":
                return None
            for k, v in fields.items():
                setattr(old, k, v)
            old.status, old.message, old.broker_order_id = "PENDING", "", None
            old.created_at = old.updated_at = now
            return old

    def update_order(self, order_id: int, **fields: Any) -> LiveOrderRow:
        with self.session() as s:
            row = s.get_one(LiveOrderRow, order_id)
            for k, v in fields.items():
                setattr(row, k, v)
            row.updated_at = self.clock()
            return row

    def open_orders(self) -> list[LiveOrderRow]:
        with self.session() as s:
            return list(
                s.scalars(
                    select(LiveOrderRow)
                    .where(LiveOrderRow.status.in_(OPEN_ORDER))
                    .order_by(LiveOrderRow.id)
                ).all()
            )

    def orders(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.session() as s:
            rows = s.scalars(select(LiveOrderRow).order_by(LiveOrderRow.id.desc()).limit(limit))
            return [row_dict(r) for r in rows.all()]

    def day_orders(self, trade_date: date, mode: str) -> list[LiveOrderRow]:
        """Every order placed (or attempted) that day in that mode, rejected ones included."""
        with self.session() as s:
            return list(
                s.scalars(
                    select(LiveOrderRow).where(
                        LiveOrderRow.trade_date == trade_date, LiveOrderRow.mode == mode
                    )
                ).all()
            )

    def has_order(self, trade_date: date, strategy: str, symbol: str) -> bool:
        with self.session() as s:
            n = s.scalar(
                select(func.count(LiveOrderRow.id)).where(
                    LiveOrderRow.trade_date == trade_date,
                    LiveOrderRow.strategy == strategy,
                    LiveOrderRow.symbol == symbol,
                )
            )
            return bool(n)

    def pending_symbols(self, mode: str) -> set[str]:
        """Symbols with a buy still working (not yet filled or rejected)."""
        return {o.symbol for o in self.open_orders() if o.mode == mode}

    # ------------------------------------------------------------------ positions

    def create_position(self, **fields: Any) -> LivePositionRow:
        with self.session() as s:
            row = LivePositionRow(status="OPEN", message="", opened_at=self.clock())
            for k, v in fields.items():
                setattr(row, k, v)
            s.add(row)
            return row

    def update_position(self, position_id: int, **fields: Any) -> LivePositionRow:
        with self.session() as s:
            row = s.get_one(LivePositionRow, position_id)
            for k, v in fields.items():
                setattr(row, k, v)
            return row

    def open_positions(self, mode: str | None = None) -> list[LivePositionRow]:
        """Positions the bot still holds (GTT pending, or GTT gone and needing attention)."""
        with self.session() as s:
            q = select(LivePositionRow).where(LivePositionRow.status.in_(("OPEN", "GTT_GONE")))
            if mode is not None:
                q = q.where(LivePositionRow.mode == mode)
            return list(s.scalars(q.order_by(LivePositionRow.id)).all())

    def positions(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.session() as s:
            rows = s.scalars(
                select(LivePositionRow).order_by(LivePositionRow.id.desc()).limit(limit)
            )
            return [row_dict(r) for r in rows.all()]
