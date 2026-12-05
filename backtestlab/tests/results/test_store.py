"""Results database: migrations, saving runs, querying trades, reclassifying, patterns."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import inspect

from backtestlab.core import registry
from backtestlab.core.enums import ExitReason, Segment, Side, TradeOutcome
from backtestlab.core.interfaces import PatternEvent
from backtestlab.core.market import IST
from backtestlab.core.models import CostBreakdown, Trade
from backtestlab.core.timeframe import Timeframe
from backtestlab.patterns.stats import Outcome, OutcomeResult, PatternRecord
from backtestlab.results.db import current_revision, head_revision, make_engine, upgrade
from backtestlab.results.store import ResultsError, ResultStore, RunMeta


def _trade(n: int, pnl_per_share: float, *, symbol: str = "TCS", stop: bool = True) -> Trade:
    t0 = datetime(2024, 1, 1, 9, 15, tzinfo=IST) + timedelta(days=3 * n)
    trade = Trade(
        trade_id=f"s-{symbol}-{n}",
        instrument=f"NSE:{symbol}",
        segment=Segment.EQUITY,
        timeframe=Timeframe.H4,
        strategy="sma_crossover",
        side=Side.LONG,
        quantity=10,
        entry_time=t0,
        entry_price=100.0,
        exit_time=t0 + timedelta(days=2),
        exit_price=100.0 + pnl_per_share,
        costs=CostBreakdown(brokerage=5.0),
        bars_held=4,
        exit_reason=ExitReason.SIGNAL,
        signal_key=f"NSE:{symbol}",
        initial_risk=50.0 if stop else None,
        signal_metadata={"pattern": "double_bottom"} if n % 2 else {},
    )
    return registry.outcome_classifiers.create("net_pnl").apply(trade)


@pytest.fixture
def store(tmp_path: Path) -> ResultStore:
    return ResultStore.open(f"sqlite:///{tmp_path / 'results.db'}")


def _meta(**kw: object) -> RunMeta:
    strategy = registry.strategies.create("sma_crossover")
    base: dict[str, object] = {
        "strategy": strategy,
        "timeframe": "4H",
        "start": "2024-01-01",
        "end": "2024-12-31",
        "initial_capital": 100_000.0,
        "universe": {"name": None, "symbols": ["TCS", "SUNPHARMA"]},
        "git_commit": "abc",
    }
    return RunMeta(**(base | kw))  # type: ignore[arg-type]


def _equity() -> pd.Series:
    idx = pd.date_range("2024-01-01 09:15", periods=50, freq="1D", tz="Asia/Kolkata")
    return pd.Series([100_000 + 100 * (i % 7) for i in range(50)], index=idx, dtype=float)


def _classify(sym: str) -> tuple[str | None, str | None]:
    return {"TCS": ("Information Technology", "IT"), "SUNPHARMA": ("Healthcare", "Pharma")}.get(
        sym, (None, None)
    )


def test_migrations_match_models(tmp_path: Path) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    from backtestlab.results.schema import Base

    engine = make_engine(f"sqlite:///{tmp_path / 'm.db'}")
    upgrade(engine)
    assert current_revision(engine) == head_revision()
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], diff
    tables = set(inspect(engine).get_table_names())
    assert {
        "strategies",
        "backtest_runs",
        "trades",
        "run_metrics",
        "equity_curve",
        "pattern_events",
        "pattern_outcomes",
    } <= tables
    upgrade(engine)  # idempotent


def test_save_and_query_run(store: ResultStore) -> None:
    trades = [_trade(i, p) for i, p in enumerate([5, -3, 0.5, 8, -1])]
    trades.append(_trade(9, 2, symbol="SUNPHARMA"))
    rid = store.start_run(_meta())
    assert store.run(rid)["status"] == "RUNNING"
    store.finish_run(rid, trades, _equity(), classify=_classify, extra_metrics={"benchmark_x": 1})
    run = store.run(rid[:5])
    assert run["status"] == "COMPLETED"
    assert run["finished_at"] is not None
    assert run["git_commit"] == "abc"

    df = store.trades([rid])
    assert len(df) == 6
    assert set(df["outcome"]) == {"SUCCESS", "FAILURE", "BREAKEVEN"}
    tcs = df[df["symbol"] == "TCS"]
    assert set(tcs["industry"]) == {"Information Technology"}
    first = df.iloc[0]
    assert first["entry_time"] == pd.Timestamp("2024-01-01 09:15", tz="Asia/Kolkata")
    assert first["r_multiple"] == pytest.approx((50 - 5) / 50)
    assert df["pattern"].notna().sum() == 3
    assert df["year"].tolist() == [2024] * 6

    o = store.overall(rid)
    assert o["trades"] == 6
    assert o["success_rate"] == pytest.approx(100 * 3 / 5)
    assert o["breakevens"] == 1
    assert o["confidence"] == "low confidence"
    assert o["benchmark_x"] == 1
    assert "sharpe" in o
    by_ind = store.metrics(rid, "industry")
    assert set(by_ind["scope_key"]) == {"Information Technology", "Healthcare"}

    assert len(store.trades(industry="healthcare")) == 1
    assert len(store.trades(outcome=["SUCCESS"], symbol="TCS")) == 2
    assert len(store.trades(since="2024-01-10")) == 3
    with pytest.raises(ResultsError, match="Unknown trade filter"):
        store.trades(nope=1)
    eq = store.equity(rid)
    assert len(eq) == 50
    assert pd.DatetimeIndex(eq.index).tz is not None
    assert eq.iloc[0] == 100_000


def test_latest_only_dedupes_repeated_configs(store: ResultStore) -> None:
    for _ in range(2):
        rid = store.start_run(_meta())
        store.finish_run(rid, [_trade(0, 5)], _equity())
    other = store.start_run(_meta(end="2024-06-30"))
    store.finish_run(other, [_trade(0, 5)], _equity())
    assert len(store.trades()) == 3
    assert len(store.trades(latest_only=True)) == 2


def test_failed_run_and_delete(store: ResultStore) -> None:
    rid = store.start_run(_meta())
    store.fail_run(rid, "boom")
    run = store.run(rid)
    assert (run["status"], run["error"]) == ("FAILED", "boom")
    assert store.trades().empty
    store.delete_run(rid)
    with pytest.raises(ResultsError):
        store.run(rid)


def test_reclassify(store: ResultStore) -> None:
    trades = [_trade(i, p) for i, p in enumerate([10, 3, -4])]
    rid = store.start_run(_meta())
    store.finish_run(rid, trades, _equity(), extra_metrics={"benchmark_index": "NIFTY 50"})
    counts = store.reclassify(rid, "r_multiple", {"min_r": 1.5})
    # R = (10*10-5)/50 = 1.9 ; (30-5)/50 = 0.5 ; (-40-5)/50 = -0.9
    assert counts == {"SUCCESS": 1, "FAILURE": 2}
    assert store.run(rid)["outcome_classifier"] == "r_multiple"
    o = store.overall(rid)
    assert o["success_rate"] == pytest.approx(100 / 3)
    assert o["benchmark_index"] == "NIFTY 50"


def test_classifiers() -> None:
    clf = registry.outcome_classifiers
    r = clf.create("r_multiple", {"min_r": 1.0})
    assert r.classify(_trade(0, 6)) is TradeOutcome.SUCCESS  # R = 1.1
    assert r.classify(_trade(0, 4)) is TradeOutcome.FAILURE  # R = 0.7, still a winner
    assert r.classify(_trade(0, 4, stop=False)) is TradeOutcome.SUCCESS  # falls back to P&L
    w = clf.create("return_within", {"min_return_pct": 3.0, "max_bars": 5})
    assert w.classify(_trade(0, 5)) is TradeOutcome.SUCCESS  # 4.5% in 4 bars
    assert w.classify(_trade(0, 2)) is TradeOutcome.FAILURE
    slow = clf.create("return_within", {"min_return_pct": 3.0, "max_bars": 3})
    assert slow.classify(_trade(0, 5)) is TradeOutcome.FAILURE
    assert clf.create("exit_reason").classify(_trade(0, -1)) is TradeOutcome.FAILURE


def test_sync_patterns(store: ResultStore) -> None:
    ev = PatternEvent(
        pattern="double_bottom",
        timestamp=datetime(2024, 3, 1, tzinfo=IST),
        start=datetime(2024, 2, 1, tzinfo=IST),
        direction=Side.LONG,
        level=100,
        target=110,
        invalidation=95,
    )
    rec = PatternRecord(
        "NSE:TCS",
        "TCS",
        "1D",
        "double_bottom",
        "chart",
        ev,
        OutcomeResult(Outcome.OPEN, 20),
        {},
        industry="Information Technology",
        id=7,
    )
    assert store.sync_patterns([rec]) == (1, 1)
    resolved = PatternRecord(
        **{**rec.__dict__, "outcome": OutcomeResult(Outcome.SUCCESS, 20, 5, None, 9.0, 1.0)}
    )
    assert store.sync_patterns([resolved]) == (1, 1)
    from sqlalchemy import text

    with store.engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM pattern_events")).scalar() == 1
        rows = c.execute(text("SELECT outcome, bars FROM pattern_outcomes")).all()
    assert [tuple(r) for r in rows] == [("success", 5)]


def test_json_columns_never_hold_nan() -> None:
    """PostgreSQL's JSON type rejects NaN, so the engine writes null for it on every database."""
    import json

    from backtestlab.results.db import json_dumps

    out = json_dumps({"a": float("nan"), "b": [1.0, float("inf")], "c": {"d": -float("inf")}})
    assert json.loads(out) == {"a": None, "b": [1.0, None], "c": {"d": None}}
    assert "NaN" not in out
