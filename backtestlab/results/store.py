"""Persist backtest runs and query them back.

    store = ResultStore.open(settings.results_url)        # migrates on first use
    run_id = store.start_run(meta)                       # RUNNING row before the engine starts
    store.finish_run(run_id, result, classify=lookup)    # trades, metrics, equity -> COMPLETED
    store.trades(industry="Pharmaceuticals", timeframe="4H", outcome="SUCCESS")

Every trade is stored with its outcome under the run's classifier; ``reclassify`` re-judges a
stored run with another classifier and recomputes its metrics (the trades themselves do not
change).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import subprocess
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import Engine, delete, func, insert, select, update
from sqlalchemy.orm import Session

from backtestlab.core import registry
from backtestlab.core.enums import TradeOutcome
from backtestlab.core.interfaces import Strategy
from backtestlab.core.models import Trade
from backtestlab.data.timeutil import now_ist
from backtestlab.results import metrics as m
from backtestlab.results.db import make_engine, upgrade
from backtestlab.results.schema import (
    EquityRow,
    MetricRow,
    PatternEventRow,
    PatternOutcomeRow,
    RunRow,
    StrategyRow,
    TradeRow,
)

METRIC_SCOPES = ("symbol", "industry", "sector", "segment", "timeframe", "year")
"""Groupings stored in ``run_metrics`` besides ``overall``."""

Classify = Callable[[str], tuple[str | None, str | None]]
"""symbol -> (industry, sector)."""


class ResultsError(ValueError):
    pass


@dataclass
class RunMeta:
    """What identifies a run, recorded before it starts."""

    strategy: Strategy[Any]
    timeframe: str
    start: str
    end: str
    initial_capital: float
    segment: str = "EQUITY"
    execution: str = ""
    timeframes: Sequence[str] = ()
    universe: dict[str, Any] = field(default_factory=dict)
    cost_profile: dict[str, Any] = field(default_factory=dict)
    outcome_classifier: str = "net_pnl"
    outcome_params: dict[str, Any] = field(default_factory=dict)
    data_snapshot: dict[str, Any] = field(default_factory=dict)
    git_commit: str | None = None
    label: str = ""

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.strategy.params.model_dump(mode="json"))

    def config_hash(self) -> str:
        """Same strategy code + params + data window + engine settings = same hash."""
        payload = {
            "strategy": self.strategy.name,
            "version": self.strategy.version,
            "code": strategy_code_hash(self.strategy),
            "params": self.params,
            "timeframe": self.timeframe,
            "timeframes": sorted(self.timeframes),
            "start": self.start,
            "end": self.end,
            "capital": self.initial_capital,
            "segment": self.segment,
            "execution": self.execution,
            "symbols": sorted(self.universe.get("symbols") or []),
            "costs": self.cost_profile,
            "outcome": [self.outcome_classifier, self.outcome_params],
        }
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(text.encode()).hexdigest()


def strategy_code_hash(strategy: Strategy[Any]) -> str:
    """SHA-256 of the strategy's source (and its rules file for YAML rule strategies)."""
    h = hashlib.sha256()
    cls = type(strategy)
    try:
        h.update(inspect.getsource(cls).encode())
    except (OSError, TypeError):
        h.update(cls.__qualname__.encode())
    src = getattr(cls, "source_path", None)
    if src is not None and Path(src).exists():
        h.update(Path(src).read_bytes())
    return h.hexdigest()


def git_commit(cwd: Path | None = None) -> str:
    """``HEAD`` commit (with ``-dirty`` when the tree has changes), else the package version."""
    here = cwd or Path(__file__).resolve().parent
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=here, capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=here,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        return f"{sha}-dirty" if dirty else sha
    except (OSError, subprocess.CalledProcessError):
        from importlib.metadata import PackageNotFoundError, version

        try:
            return f"backtestlab=={version('backtestlab')}"
        except PackageNotFoundError:
            return ""


def utc(value: Any) -> datetime:
    """Naive UTC datetime for storage (SQLite keeps no offset; naive input is IST)."""
    ts = pd.Timestamp(value)
    ts = ts.tz_localize(m.IST) if ts.tzinfo is None else ts
    return ts.tz_convert("UTC").tz_localize(None).to_pydatetime()


def trade_row(run_id: str, t: Trade, classify: Classify | None) -> dict[str, Any]:
    industry, sector = classify(t.symbol) if classify else (None, None)
    pattern = t.signal_metadata.get("pattern")
    return {
        "run_id": run_id,
        "trade_id": t.trade_id,
        "strategy": t.strategy,
        "instrument": t.instrument,
        "symbol": t.symbol,
        "industry": industry,
        "sector": sector,
        "segment": t.segment.value,
        "timeframe": t.timeframe.value,
        "side": t.side.value,
        "product": t.product.value if t.product else None,
        "entry_time": utc(t.entry_time),
        "entry_price": t.entry_price,
        "exit_time": utc(t.exit_time),
        "exit_price": t.exit_price,
        "quantity": t.quantity,
        "gross_pnl": t.gross_pnl,
        "costs": t.costs.total,
        "charges": t.costs.charges,
        "slippage": t.costs.slippage,
        "net_pnl": t.net_pnl,
        "return_pct": t.return_pct,
        "initial_risk": t.initial_risk,
        "r_multiple": t.r_multiple,
        "mae": t.mae,
        "mfe": t.mfe,
        "bars_held": t.bars_held,
        "exit_reason": t.exit_reason.value,
        "outcome": (t.outcome or TradeOutcome.BREAKEVEN).value,
        "pattern": str(pattern) if pattern is not None else None,
        "signal_metadata": dict(t.signal_metadata),
        "cost_breakdown": t.costs.model_dump(mode="json"),
        "tag": t.tag,
    }


def metric_rows(
    run_id: str,
    trades: pd.DataFrame,
    equity: pd.Series,
    initial_capital: float,
    extra: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """``run_metrics`` rows: overall trade + equity stats (+ ``extra``, e.g. benchmarks) and
    trade stats per symbol / industry / sector / segment / timeframe / year."""
    rows: list[dict[str, Any]] = []

    def add(scope: str, key: str, stats: Mapping[str, Any]) -> None:
        for name, v in stats.items():
            if isinstance(v, bool) or v is None or isinstance(v, (int, float)):
                num = None if v is None else float(v)
                rows.append(_metric(run_id, scope, key, name, num, None))
            else:
                rows.append(_metric(run_id, scope, key, name, None, str(v)))

    overall = m.trade_stats(trades)
    span = None
    if len(equity):
        span = (equity.index[0], equity.index[-1])
        if len(trades):
            overall["exposure_pct"] = m.exposure_pct(trades, span)
    add("overall", "", overall | m.equity_stats(equity, initial_capital) | dict(extra or {}))
    df = m.with_year(trades)
    for scope in METRIC_SCOPES:
        if df.empty or scope not in df.columns:
            continue
        for key, grp in df.groupby(df[scope].fillna("(none)").astype(str)):
            add(scope, str(key), m.trade_stats(grp))
    return rows


def _metric(  # noqa: PLR0917
    run_id: str, scope: str, key: str, name: str, value: float | None, text: str | None
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "scope": scope,
        "scope_key": key,
        "metric": name,
        "value": value,
        "text": text,
    }


class ResultStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @classmethod
    def open(cls, url: str) -> ResultStore:
        engine = make_engine(url)
        upgrade(engine)
        return cls(engine)

    def close(self) -> None:
        self.engine.dispose()

    # ------------------------------------------------------------------ writing

    def strategy_id(self, s: Session, strategy: Strategy[Any]) -> int:
        name = strategy.name or type(strategy).__name__
        code = strategy_code_hash(strategy)
        found = s.scalar(
            select(StrategyRow.id).where(
                StrategyRow.name == name,
                StrategyRow.version == strategy.version,
                StrategyRow.code_hash == code,
            )
        )
        if found is not None:
            return found
        row = StrategyRow(
            name=name,
            version=strategy.version,
            code_hash=code,
            params_schema=strategy.params_model.model_json_schema(),
            description=(inspect.getdoc(type(strategy)) or "").split("\n", 1)[0],
            created_at=utc(now_ist()),
        )
        s.add(row)
        s.flush()
        return row.id

    def start_run(self, meta: RunMeta) -> str:
        run_id = uuid.uuid4().hex[:12]
        with Session(self.engine) as s, s.begin():
            sid = self.strategy_id(s, meta.strategy)
            s.add(
                RunRow(
                    id=run_id,
                    strategy_id=sid,
                    strategy=meta.strategy.name or type(meta.strategy).__name__,
                    strategy_version=meta.strategy.version,
                    params=meta.params,
                    config_hash=meta.config_hash(),
                    universe=meta.universe,
                    segment=meta.segment,
                    execution=meta.execution,
                    timeframe=meta.timeframe,
                    timeframes=list(meta.timeframes or [meta.timeframe]),
                    start_date=meta.start,
                    end_date=meta.end,
                    initial_capital=meta.initial_capital,
                    cost_profile=meta.cost_profile,
                    outcome_classifier=meta.outcome_classifier,
                    outcome_params=meta.outcome_params,
                    started_at=utc(now_ist()),
                    finished_at=None,
                    status="RUNNING",
                    error=None,
                    git_commit=meta.git_commit if meta.git_commit is not None else git_commit(),
                    data_snapshot=meta.data_snapshot,
                    notes=[],
                    label=meta.label,
                )
            )
        return run_id

    def finish_run(
        self,
        run_id: str,
        trades: Sequence[Trade],
        equity: pd.Series,
        *,
        classify: Classify | None = None,
        extra_metrics: Mapping[str, Any] | None = None,
        notes: Sequence[str] = (),
    ) -> None:
        """Store trades, equity and metrics, and mark the run COMPLETED (all or nothing)."""
        rows = [trade_row(run_id, t, classify) for t in trades]
        frame = pd.DataFrame(rows)
        with Session(self.engine) as s, s.begin():
            run = self._run(s, run_id)
            if rows:
                s.execute(insert(TradeRow), rows)
            eq = equity.dropna()
            if len(eq):
                dd = m.drawdown(eq.astype(float))
                s.execute(
                    insert(EquityRow),
                    [
                        {
                            "run_id": run_id,
                            "timestamp": utc(ts),
                            "equity": float(v),
                            "drawdown": float(d),
                        }
                        for ts, v, d in zip(eq.index, eq.to_numpy(), dd.to_numpy(), strict=True)
                    ],
                )
            mrows = metric_rows(run_id, frame, eq, run.initial_capital, extra_metrics)
            if mrows:
                s.execute(insert(MetricRow), mrows)
            run.status = "COMPLETED"
            run.finished_at = utc(now_ist())
            run.notes = list(notes)[:500]

    def fail_run(self, run_id: str, error: str) -> None:
        with Session(self.engine) as s, s.begin():
            run = self._run(s, run_id)
            run.status = "FAILED"
            run.error = error[:5000]
            run.finished_at = utc(now_ist())

    def delete_run(self, run_id: str) -> None:
        with Session(self.engine) as s, s.begin():
            s.delete(self._run(s, run_id))

    def reclassify(self, run_id: str, classifier: str, params: Mapping[str, Any]) -> dict[str, int]:
        """Re-judge every trade of a run with another classifier and recompute its metrics.
        Returns the new outcome counts."""
        clf = registry.outcome_classifiers.create(classifier, dict(params))
        run_id = self.resolve(run_id)
        with Session(self.engine) as s, s.begin():
            run = self._run(s, run_id)
            counts: dict[str, int] = {}
            for row in s.scalars(select(TradeRow).where(TradeRow.run_id == run_id)):
                outcome = clf.classify(_trade_from_row(row)).value
                row.outcome = outcome
                counts[outcome] = counts.get(outcome, 0) + 1
            run.outcome_classifier = classifier
            run.outcome_params = clf.params.model_dump(mode="json")
            keep = {
                r.metric: (r.value, r.text)
                for r in s.scalars(
                    select(MetricRow).where(
                        MetricRow.run_id == run_id,
                        MetricRow.scope == "overall",
                        MetricRow.metric.like("benchmark_%"),
                    )
                )
            }
            s.execute(delete(MetricRow).where(MetricRow.run_id == run_id))
            s.flush()
            trades = self._trades_frame(s, [run_id])
            equity = self._equity(s, run_id)
            mrows = metric_rows(run_id, trades, equity, run.initial_capital)
            mrows += [_metric(run_id, "overall", "", k, v, t) for k, (v, t) in keep.items()]
            s.execute(insert(MetricRow), mrows)
        return counts

    # ------------------------------------------------------------------ reading

    def resolve(self, run_id: str) -> str:
        """Full run id from a unique prefix."""
        with Session(self.engine) as s:
            ids = list(s.scalars(select(RunRow.id).where(RunRow.id.like(f"{run_id}%")).limit(2)))
        if not ids:
            raise ResultsError(f"No run {run_id!r}; `backtestlab results runs` lists them")
        if len(ids) > 1:
            raise ResultsError(f"Run id prefix {run_id!r} is ambiguous; give more characters")
        return ids[0]

    def _run(self, s: Session, run_id: str) -> RunRow:
        run = s.get(RunRow, run_id)
        if run is None:
            raise ResultsError(f"No run {run_id!r}")
        return run

    def run(self, run_id: str) -> dict[str, Any]:
        rid = self.resolve(run_id)
        with Session(self.engine) as s:
            run = self._run(s, rid)
            out = {c.name: getattr(run, c.name) for c in RunRow.__table__.columns}
        return out

    def runs(
        self,
        strategy: str | None = None,
        status: str | None = None,
        limit: int | None = None,
    ) -> pd.DataFrame:
        q = select(RunRow).order_by(RunRow.started_at.desc())
        if strategy:
            q = q.where(RunRow.strategy == strategy)
        if status:
            q = q.where(RunRow.status == status.upper())
        if limit:
            q = q.limit(limit)
        cols = [c.name for c in RunRow.__table__.columns]
        with Session(self.engine) as s:
            rows = [{c: getattr(r, c) for c in cols} for r in s.scalars(q)]
            counts = {
                rid: int(n)
                for rid, n in s.execute(
                    select(TradeRow.run_id, func.count()).group_by(TradeRow.run_id)
                )
            }
        df = pd.DataFrame(rows, columns=cols)
        df["trades"] = [counts.get(r, 0) for r in df["id"]]
        return df

    def metrics(self, run_id: str, scope: str | None = "overall") -> pd.DataFrame:
        rid = self.resolve(run_id)
        q = select(MetricRow).where(MetricRow.run_id == rid)
        if scope:
            q = q.where(MetricRow.scope == scope)
        with Session(self.engine) as s:
            rows = [
                {
                    "scope": r.scope,
                    "scope_key": r.scope_key,
                    "metric": r.metric,
                    "value": r.value if r.text is None else r.text,
                }
                for r in s.scalars(q.order_by(MetricRow.id))
            ]
        return pd.DataFrame(rows, columns=["scope", "scope_key", "metric", "value"])

    def overall(self, run_id: str) -> dict[str, Any]:
        df = self.metrics(run_id, "overall")
        return dict(zip(df["metric"], df["value"], strict=True))

    def equity(self, run_id: str) -> pd.Series:
        rid = self.resolve(run_id)
        with Session(self.engine) as s:
            return self._equity(s, rid)

    def _equity(self, s: Session, run_id: str) -> pd.Series:
        rows = s.execute(
            select(EquityRow.timestamp, EquityRow.equity)
            .where(EquityRow.run_id == run_id)
            .order_by(EquityRow.timestamp)
        ).all()
        if not rows:
            return pd.Series(dtype=float, name="equity")
        idx = pd.DatetimeIndex([r[0] for r in rows])
        idx = idx.tz_localize("UTC") if idx.tz is None else idx
        return pd.Series(
            [r[1] for r in rows], index=idx.tz_convert(m.IST), name="equity", dtype=float
        )

    def trades(
        self,
        run_ids: Iterable[str] | None = None,
        *,
        latest_only: bool = False,
        **filters: Any,
    ) -> pd.DataFrame:
        """Trades of completed runs joined with run fields, newest run first.

        ``filters``: any trade / run column = value (a list or tuple means IN), plus ``year``
        and ``since`` / ``until`` (exit date). ``latest_only`` keeps only the newest completed
        run per (strategy, config hash), so repeated runs are not double counted.
        """
        with Session(self.engine) as s:
            ids = None if run_ids is None else [self.resolve(r) for r in run_ids]
            df = self._trades_frame(s, ids, latest_only=latest_only)
        return _filter(df, filters)

    def _trades_frame(
        self, s: Session, run_ids: Sequence[str] | None, *, latest_only: bool = False
    ) -> pd.DataFrame:
        q = select(
            TradeRow,
            RunRow.strategy_version,
            RunRow.config_hash,
            RunRow.outcome_classifier,
            RunRow.started_at,
        ).join(RunRow, TradeRow.run_id == RunRow.id)
        if run_ids is not None:
            q = q.where(TradeRow.run_id.in_(run_ids))
        else:
            q = q.where(RunRow.status == "COMPLETED")
        if latest_only:
            q = q.where(TradeRow.run_id.in_(self._latest_ids(s)))
        cols = [c.name for c in TradeRow.__table__.columns]
        rows = []
        for t, ver, chash, clf, started in s.execute(q.order_by(TradeRow.id)):
            row = {c: getattr(t, c) for c in cols}
            row.update(
                strategy_version=ver,
                config_hash=chash,
                outcome_classifier=clf,
                run_started_at=started,
            )
            rows.append(row)
        extra = ["strategy_version", "config_hash", "outcome_classifier", "run_started_at"]
        df = pd.DataFrame(rows, columns=cols + extra)
        for c in ("entry_time", "exit_time"):
            ts = pd.to_datetime(df[c], utc=True)
            df[c] = ts.dt.tz_convert(m.IST)
        return m.with_year(df) if len(df) else df.assign(year=pd.Series(dtype=int))

    def _latest_ids(self, s: Session) -> list[str]:
        rows = s.execute(
            select(RunRow.id, RunRow.strategy, RunRow.config_hash, RunRow.started_at).where(
                RunRow.status == "COMPLETED"
            )
        ).all()
        best: dict[tuple[str, str], tuple[datetime, str]] = {}
        for rid, strat, chash, started in rows:
            k = (strat, chash)
            if k not in best or started > best[k][0]:
                best[k] = (started, rid)
        return [v[1] for v in best.values()]

    # ------------------------------------------------------------------ patterns

    def sync_patterns(self, records: Iterable[Any]) -> tuple[int, int]:
        """Mirror Phase 6 ``PatternRecord``s into ``pattern_events`` / ``pattern_outcomes``
        (upsert on the event's identity, one outcome row per horizon). Returns
        (events, outcomes) written."""
        n_ev = n_out = 0
        with Session(self.engine) as s, s.begin():
            for rec in records:
                ev = rec.event
                start = pd.Timestamp(ev.start).isoformat() if ev.start is not None else None
                confirmed = pd.Timestamp(ev.timestamp).isoformat()
                row = s.scalar(
                    select(PatternEventRow).where(
                        PatternEventRow.instrument_key == rec.instrument_key,
                        PatternEventRow.timeframe == rec.timeframe,
                        PatternEventRow.pattern == ev.pattern,
                        PatternEventRow.confirmed_at == confirmed,
                        PatternEventRow.start == start,
                    )
                )
                values = {
                    "source_id": rec.id,
                    "instrument_key": rec.instrument_key,
                    "symbol": rec.symbol,
                    "timeframe": rec.timeframe,
                    "pattern": ev.pattern,
                    "detector": rec.detector,
                    "kind": rec.kind,
                    "direction": ev.direction.value if ev.direction else None,
                    "start": start,
                    "end_at": pd.Timestamp(ev.end).isoformat() if ev.end is not None else None,
                    "confirmed_at": confirmed,
                    "level": ev.level,
                    "target": ev.target,
                    "invalidation": ev.invalidation,
                    "confidence": ev.confidence,
                    "industry": rec.industry,
                    "sector": rec.sector,
                    "params": rec.params,
                    "event": json.loads(ev.model_dump_json()),
                    "scanned_at": now_ist().isoformat(),
                }
                if row is None:
                    row = PatternEventRow(**values)
                    s.add(row)
                    s.flush()
                else:
                    s.execute(
                        update(PatternEventRow).where(PatternEventRow.id == row.id).values(**values)
                    )
                n_ev += 1
                o = rec.outcome
                s.execute(
                    delete(PatternOutcomeRow).where(
                        PatternOutcomeRow.event_id == row.id,
                        PatternOutcomeRow.horizon == o.horizon,
                    )
                )
                s.add(
                    PatternOutcomeRow(
                        event_id=row.id,
                        horizon=o.horizon,
                        outcome=str(o.outcome.value),
                        bars=o.bars,
                        resolved_at=(
                            pd.Timestamp(o.resolved_at).isoformat() if o.resolved_at else None
                        ),
                        mfe_pct=o.mfe_pct,
                        mae_pct=o.mae_pct,
                    )
                )
                n_out += 1
        return n_ev, n_out


def _filter(df: pd.DataFrame, filters: Mapping[str, Any]) -> pd.DataFrame:
    out = df
    for k, v in filters.items():
        if v is None or (isinstance(v, (list, tuple)) and not v):
            continue
        if k in ("since", "until"):
            day = pd.Timestamp(v).date()
            dates = pd.DatetimeIndex(out["exit_time"]).date
            out = out[dates >= day] if k == "since" else out[dates <= day]
            continue
        if k not in out.columns:
            raise ResultsError(f"Unknown trade filter {k!r}")
        vals = list(v) if isinstance(v, (list, tuple, set)) else [v]
        col = out[k]
        if pd.api.types.is_numeric_dtype(col):
            out = out[col.isin(pd.to_numeric(pd.Series(vals)).tolist())]
        else:
            low = {str(x).lower() for x in vals}
            out = out[col.astype(str).str.lower().isin(low)]
    return out


def _trade_from_row(row: TradeRow) -> Trade:
    """Rebuild enough of a :class:`Trade` to re-run a classifier on a stored trade."""
    from backtestlab.core.models import CostBreakdown

    return Trade.model_validate(
        {
            "trade_id": row.trade_id,
            "instrument": row.instrument,
            "segment": row.segment,
            "timeframe": row.timeframe,
            "strategy": row.strategy,
            "side": row.side,
            "quantity": row.quantity,
            "entry_time": _ist(row.entry_time),
            "entry_price": row.entry_price,
            "exit_time": _ist(row.exit_time),
            "exit_price": row.exit_price,
            "costs": CostBreakdown.model_validate(row.cost_breakdown or {}),
            "product": row.product,
            "mae": row.mae,
            "mfe": row.mfe,
            "bars_held": row.bars_held,
            "exit_reason": row.exit_reason,
            "tag": row.tag,
            "signal_key": None,
            "initial_risk": row.initial_risk,
            "signal_metadata": row.signal_metadata or {},
        }
    )


def _ist(value: datetime) -> datetime:
    ts = pd.Timestamp(value)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts
    return ts.tz_convert(m.IST).to_pydatetime()
