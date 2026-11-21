from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.enums import Side
from backtestlab.core.interfaces import PatternEvent
from backtestlab.data.db import MetaDB
from backtestlab.patterns.plot import plot_pattern, save_chart
from backtestlab.patterns.scan import scan_bars, select_detectors
from backtestlab.patterns.stats import (
    Outcome,
    PatternRecord,
    PatternStore,
    evaluate_outcome,
)
from backtestlab.tests.patterns.synth import path
from backtestlab.tests.patterns.test_chart_patterns import CASES


def event_at(
    bars: pd.DataFrame, i: int, side: Side | None, target: float, stop: float
) -> PatternEvent:
    return PatternEvent(
        pattern="test",
        timestamp=bars.index[i].to_pydatetime(),
        direction=side,
        target=target,
        invalidation=stop,
    )


@pytest.fixture
def ramp() -> pd.DataFrame:
    # 100 -> 120 over 20 bars, then back to 100 by bar 40
    return path([(0, 100), (20, 120), (40, 100)], wick=0.0)


def test_outcome_success_failure_expired_open(ramp: pd.DataFrame) -> None:
    r = evaluate_outcome(ramp, event_at(ramp, 5, Side.LONG, target=110, stop=95), horizon=20)
    assert r.outcome is Outcome.SUCCESS
    assert r.bars == 5  # close 110 on bar 10
    assert r.resolved_at == ramp.index[10]
    assert r.mfe_pct is not None
    assert r.mfe_pct > 0

    r = evaluate_outcome(ramp, event_at(ramp, 20, Side.LONG, target=130, stop=115), horizon=20)
    assert r.outcome is Outcome.FAILURE
    assert r.bars == 5

    r = evaluate_outcome(ramp, event_at(ramp, 20, Side.SHORT, target=105, stop=125), horizon=20)
    assert r.outcome is Outcome.SUCCESS

    r = evaluate_outcome(ramp, event_at(ramp, 2, Side.LONG, target=200, stop=50), horizon=10)
    assert r.outcome is Outcome.EXPIRED
    assert r.bars == 10

    r = evaluate_outcome(ramp, event_at(ramp, 35, Side.LONG, target=200, stop=50), horizon=10)
    assert r.outcome is Outcome.OPEN

    r = evaluate_outcome(ramp, event_at(ramp, 5, None, target=1, stop=1))
    assert r.outcome is Outcome.NA


def test_bar_touching_target_and_stop_counts_as_failure(ramp: pd.DataFrame) -> None:
    bars = ramp.copy()
    bars.loc[bars.index[6], "high"] = 150.0
    bars.loc[bars.index[6], "low"] = 90.0
    r = evaluate_outcome(bars, event_at(bars, 5, Side.LONG, target=140, stop=95))
    assert r.outcome is Outcome.FAILURE


def _records() -> list[PatternRecord]:
    waypoints, params, _, _ = CASES["double_top"]
    bars = path([*waypoints, (95, 90)])
    dets = select_detectors(["double_top", "doji"], params={"double_top": params})
    found = scan_bars(bars, dets, horizon=20)
    recs = []
    for f in found:
        recs.append(
            PatternRecord(
                instrument_key="NSE:TCS",
                symbol="TCS",
                timeframe="1D",
                detector=f.detector.name,
                kind=f.detector.kind,
                event=f.event,
                outcome=f.outcome,
                params=f.detector.params.model_dump(mode="json"),
                industry="IT - Software",
                sector="Information Technology",
            )
        )
    return recs


def test_store_round_trip_upsert_and_stats(tmp_path: Path) -> None:
    store = PatternStore(MetaDB(tmp_path / "meta.db"))
    recs = _records()
    top = next(r for r in recs if r.pattern == "double_top")
    assert top.outcome.outcome is Outcome.SUCCESS  # the slide to 90 reaches the ~99.3 target
    ids = store.save(recs)
    assert len(set(ids)) == len(recs)
    assert store.save(recs) == ids  # re-scan updates in place

    got = store.get(ids[recs.index(top)])
    assert got is not None
    assert got.event == top.event
    assert got.outcome == top.outcome
    assert got.industry == "IT - Software"

    stats = store.stats(("pattern", "timeframe", "industry"))
    row = stats[stats["pattern"] == "double_top"].iloc[0]
    assert (row["n"], row["success"], row["success_rate"]) == (1, 1, 1.0)
    assert "doji" not in set(stats["pattern"])  # neutral: no outcome
    assert store.query(patterns=["double_top"])[0].symbol == "TCS"
    with pytest.raises(ValueError, match="cannot group"):
        store.stats(("colour",))


def test_select_detectors_by_event_name_and_kind() -> None:
    assert [d.name for d in select_detectors(["support_zone"])] == ["support_resistance"]
    assert {d.kind for d in select_detectors(kind="candlestick")} == {"candlestick"}
    assert len(select_detectors(kind="all")) == len(registry.patterns.names())
    with pytest.raises(registry.UnknownPluginError):
        select_detectors(["nope"])


def test_scan_since_filters_but_keeps_warmup() -> None:
    waypoints, params, _, breakout = CASES["double_top"]
    bars = path(waypoints)
    dets = select_detectors(["double_top"], params={"double_top": params})
    assert len(scan_bars(bars, dets, since=bars.index[breakout].to_pydatetime())) == 1
    assert scan_bars(bars, dets, since=bars.index[breakout + 1].to_pydatetime()) == []


@pytest.mark.parametrize("name", ["head_and_shoulders", "ascending_triangle", "bull_flag"])
def test_plot_pattern(name: str, tmp_path: Path) -> None:
    waypoints, params, _, _ = CASES[name]
    bars = path(waypoints)
    (e,) = registry.patterns.create(name, params).detect(bars)
    fig = plot_pattern(bars, e, pad=5)
    types = [t.type for t in fig.data]
    assert types[0] == "candlestick"
    assert "bar" in types  # volume
    names = {t.name for t in fig.data}
    assert {ln.label for ln in e.lines} <= names
    assert any(n.startswith("target") for n in names)
    assert "key points" in names
    assert name in fig.layout.title.text
    out = save_chart(fig, tmp_path / "c" / "chart.html")
    assert out.read_text().count("plotly") > 0
