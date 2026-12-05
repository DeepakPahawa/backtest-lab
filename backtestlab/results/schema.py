"""Results database schema (SQLAlchemy 2.0 ORM). Alembic migrations in ``migrations/`` own the
real schema; change a model here, then add a revision (see ``docs/results.md``).

Tables:

* ``strategies``       - one row per (name, version, code hash), with the params JSON Schema;
* ``backtest_runs``    - everything that identifies a run and how it went;
* ``trades``           - every closed trade with its outcome, R multiple and signal metadata;
* ``run_metrics``      - one value per (run, scope, scope key, metric);
* ``equity_curve``     - the run's equity and drawdown per bar;
* ``pattern_events`` / ``pattern_outcomes`` - pattern detections and their forward outcomes,
  mirrored from the Phase 6 pattern store (``backtestlab results sync-patterns``);
* ``experiments`` / ``experiment_jobs`` - batch experiment matrices and their job queue
  (``backtestlab experiment ...``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}  # noqa: RUF012


class StrategyRow(Base):
    __tablename__ = "strategies"
    __table_args__ = (UniqueConstraint("name", "version", "code_hash"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    version: Mapped[str] = mapped_column(String(50))
    code_hash: Mapped[str] = mapped_column(String(64))
    params_schema: Mapped[dict[str, Any]] = mapped_column(default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RunRow(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id"), index=True)
    strategy: Mapped[str] = mapped_column(String(200), index=True)
    strategy_version: Mapped[str] = mapped_column(String(50))
    params: Mapped[dict[str, Any]] = mapped_column(default=dict)
    config_hash: Mapped[str] = mapped_column(String(64), index=True)
    universe: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """``{"name": ..., "symbols": [...], "spec": {...}}``."""
    segment: Mapped[str] = mapped_column(String(20))
    execution: Mapped[str] = mapped_column(String(200), default="")
    timeframe: Mapped[str] = mapped_column(String(10), index=True)
    timeframes: Mapped[list[Any]] = mapped_column(default=list)
    start_date: Mapped[str] = mapped_column(String(10))
    end_date: Mapped[str] = mapped_column(String(10))
    initial_capital: Mapped[float] = mapped_column(Float)
    cost_profile: Mapped[dict[str, Any]] = mapped_column(default=dict)
    outcome_classifier: Mapped[str] = mapped_column(String(100))
    outcome_params: Mapped[dict[str, Any]] = mapped_column(default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), index=True)
    error: Mapped[str | None] = mapped_column(Text)
    git_commit: Mapped[str] = mapped_column(String(64), default="")
    data_snapshot: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """Per series: first / last bar and row count of the data the run read."""
    notes: Mapped[list[Any]] = mapped_column(default=list)
    label: Mapped[str] = mapped_column(String(200), default="")

    trades: Mapped[list[TradeRow]] = relationship(
        back_populates="run", cascade="all, delete-orphan", passive_deletes=True
    )


class TradeRow(Base):
    __tablename__ = "trades"
    __table_args__ = (
        Index("ix_trades_group", "industry", "timeframe", "outcome"),
        UniqueConstraint("run_id", "trade_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("backtest_runs.id", ondelete="CASCADE"), index=True
    )
    trade_id: Mapped[str] = mapped_column(String(200))
    strategy: Mapped[str] = mapped_column(String(200), index=True)
    instrument: Mapped[str] = mapped_column(String(100))
    """Traded contract key (``NFO:NIFTY24DECFUT`` for a future)."""
    symbol: Mapped[str] = mapped_column(String(100), index=True)
    """Signal-series symbol (the underlying for derivatives)."""
    industry: Mapped[str | None] = mapped_column(String(200))
    sector: Mapped[str | None] = mapped_column(String(200))
    segment: Mapped[str] = mapped_column(String(20))
    timeframe: Mapped[str] = mapped_column(String(10))
    side: Mapped[str] = mapped_column(String(5))
    product: Mapped[str | None] = mapped_column(String(10))
    entry_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entry_price: Mapped[float] = mapped_column(Float)
    exit_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    exit_price: Mapped[float] = mapped_column(Float)
    quantity: Mapped[int] = mapped_column(Integer)
    gross_pnl: Mapped[float] = mapped_column(Float)
    costs: Mapped[float] = mapped_column(Float)
    charges: Mapped[float] = mapped_column(Float)
    slippage: Mapped[float] = mapped_column(Float)
    net_pnl: Mapped[float] = mapped_column(Float)
    return_pct: Mapped[float] = mapped_column(Float)
    initial_risk: Mapped[float | None] = mapped_column(Float)
    r_multiple: Mapped[float | None] = mapped_column(Float)
    mae: Mapped[float] = mapped_column(Float)
    mfe: Mapped[float] = mapped_column(Float)
    bars_held: Mapped[int] = mapped_column(Integer)
    exit_reason: Mapped[str] = mapped_column(String(30))
    outcome: Mapped[str] = mapped_column(String(10), index=True)
    pattern: Mapped[str | None] = mapped_column(String(100), index=True)
    signal_metadata: Mapped[dict[str, Any]] = mapped_column(default=dict)
    cost_breakdown: Mapped[dict[str, Any]] = mapped_column(default=dict)
    tag: Mapped[str] = mapped_column(Text, default="")

    run: Mapped[RunRow] = relationship(back_populates="trades")


class MetricRow(Base):
    __tablename__ = "run_metrics"
    __table_args__ = (
        UniqueConstraint("run_id", "scope", "scope_key", "metric"),
        Index("ix_run_metrics_lookup", "scope", "metric"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("backtest_runs.id", ondelete="CASCADE"), index=True
    )
    scope: Mapped[str] = mapped_column(String(20))
    """``overall`` or a grouping: symbol, industry, sector, segment, timeframe, year."""
    scope_key: Mapped[str] = mapped_column(String(200), default="")
    metric: Mapped[str] = mapped_column(String(100))
    value: Mapped[float | None] = mapped_column(Float)
    text: Mapped[str | None] = mapped_column(Text)
    """For non-numeric metrics (benchmark name, confidence label)."""


class EquityRow(Base):
    __tablename__ = "equity_curve"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("backtest_runs.id", ondelete="CASCADE"), primary_key=True
    )
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    equity: Mapped[float] = mapped_column(Float)
    drawdown: Mapped[float] = mapped_column(Float)
    """Fraction below the running peak, <= 0."""


class PatternEventRow(Base):
    __tablename__ = "pattern_events"
    __table_args__ = (
        UniqueConstraint("instrument_key", "timeframe", "pattern", "confirmed_at", "start"),
        Index("ix_pattern_events_group", "pattern", "timeframe", "industry"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int | None] = mapped_column(Integer, index=True)
    """Row id in the metadata database's pattern store."""
    instrument_key: Mapped[str] = mapped_column(String(100))
    symbol: Mapped[str] = mapped_column(String(100), index=True)
    timeframe: Mapped[str] = mapped_column(String(10))
    pattern: Mapped[str] = mapped_column(String(100))
    detector: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))
    direction: Mapped[str | None] = mapped_column(String(5))
    start: Mapped[str | None] = mapped_column(String(40))
    end_at: Mapped[str | None] = mapped_column(String(40))
    confirmed_at: Mapped[str] = mapped_column(String(40))
    level: Mapped[float | None] = mapped_column(Float)
    target: Mapped[float | None] = mapped_column(Float)
    invalidation: Mapped[float | None] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float)
    industry: Mapped[str | None] = mapped_column(String(200))
    sector: Mapped[str | None] = mapped_column(String(200))
    params: Mapped[dict[str, Any]] = mapped_column(default=dict)
    event: Mapped[dict[str, Any]] = mapped_column(default=dict)
    scanned_at: Mapped[str] = mapped_column(String(40))

    outcomes: Mapped[list[PatternOutcomeRow]] = relationship(
        back_populates="event_row", cascade="all, delete-orphan", passive_deletes=True
    )


class PatternOutcomeRow(Base):
    __tablename__ = "pattern_outcomes"
    __table_args__ = (UniqueConstraint("event_id", "horizon"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        ForeignKey("pattern_events.id", ondelete="CASCADE"), index=True
    )
    horizon: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(10), index=True)
    bars: Mapped[int | None] = mapped_column(Integer)
    resolved_at: Mapped[str | None] = mapped_column(String(40))
    mfe_pct: Mapped[float | None] = mapped_column(Float)
    mae_pct: Mapped[float | None] = mapped_column(Float)

    event_row: Mapped[PatternEventRow] = relationship(back_populates="outcomes")


class ExperimentRow(Base):
    __tablename__ = "experiments"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    spec_hash: Mapped[str] = mapped_column(String(64), index=True)
    spec: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """The validated experiment spec, as run."""
    status: Mapped[str] = mapped_column(String(20), index=True)
    """``RUNNING`` / ``INTERRUPTED`` / ``COMPLETED`` / ``FAILED``."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    git_commit: Mapped[str] = mapped_column(String(64), default="")

    jobs: Mapped[list[ExperimentJobRow]] = relationship(
        back_populates="experiment", cascade="all, delete-orphan", passive_deletes=True
    )


class ExperimentJobRow(Base):
    """One cell of the matrix: strategy x universe x timeframe (with its whole param search)."""

    __tablename__ = "experiment_jobs"
    __table_args__ = (UniqueConstraint("experiment_id", "job_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    experiment_id: Mapped[str] = mapped_column(
        ForeignKey("experiments.id", ondelete="CASCADE"), index=True
    )
    job_key: Mapped[str] = mapped_column(String(300))
    strategy: Mapped[str] = mapped_column(String(200))
    universe: Mapped[str] = mapped_column(String(200))
    timeframe: Mapped[str] = mapped_column(String(10))
    config_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    """``PENDING`` / ``RUNNING`` / ``DONE`` / ``CACHED`` / ``FAILED`` / ``NO_DATA`` /
    ``SKIPPED``."""
    reason: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict[str, Any] | None] = mapped_column()
    error: Mapped[str | None] = mapped_column(Text)
    cached_from: Mapped[int | None] = mapped_column(Integer)
    """For ``CACHED``: the job whose result was reused."""
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_s: Mapped[float | None] = mapped_column(Float)

    experiment: Mapped[ExperimentRow] = relationship(back_populates="jobs")
