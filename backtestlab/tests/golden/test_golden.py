"""Golden-file regression tests: sample strategies, indicators and pattern detectors on fixed
synthetic data must reproduce stored results, so behaviour never changes silently.

A failure means a number moved. If the change is intended (a fixed bug, a new cost rule),
regenerate and review the diff of ``tests/golden/data/*.json`` in the same commit::

    UPDATE_GOLDEN=1 uv run pytest backtestlab/tests/golden
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.backtester import Backtester, EngineConfig
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.patterns.scan import select_detectors
from backtestlab.sdk.testing import SYNTH, frames_from_h1, synthetic_h1

DATA = Path(__file__).parent / "data"
UPDATE = os.environ.get("UPDATE_GOLDEN") == "1"
H1, H4, D1, W1 = Timeframe.H1, Timeframe.H4, Timeframe.D1, Timeframe.W1
STRATEGIES = [
    "buy_and_hold",
    "sma_crossover",
    "rsi_mean_reversion",
    "price_vs_vwap",
    "mtf_trend_pullback",
    "pattern_breakout",
    "rsi_ema_pullback",
]
REL = 1e-9


@pytest.fixture(scope="module")
def frames() -> dict[Timeframe, pd.DataFrame]:
    h1 = synthetic_h1(seed=3, cycle_bars=300, cycle_amp=0.15)
    return frames_from_h1(h1, [H1, H4, D1, W1])


def check(name: str, actual: dict[str, Any]) -> None:
    """Compare ``actual`` with ``data/<name>.json`` (floats to ``REL``)."""
    path = DATA / f"{name}.json"
    actual = json.loads(json.dumps(actual))  # what a stored file would hold
    if UPDATE:
        path.write_text(json.dumps(actual, indent=1, sort_keys=True) + "\n")
        return
    assert path.exists(), f"{path.name} missing: run with UPDATE_GOLDEN=1 and commit it"
    expected = json.loads(path.read_text())
    diffs: list[str] = []
    compare(expected, actual, name, diffs)
    assert not diffs, (
        f"{name} changed ({len(diffs)} difference(s)); first ones:\n  "
        + "\n  ".join(diffs[:8])
        + "\nIf intended: UPDATE_GOLDEN=1 uv run pytest backtestlab/tests/golden"
    )


def compare(exp: Any, act: Any, where: str, out: list[str]) -> None:
    if isinstance(exp, dict) and isinstance(act, dict):
        for k in sorted(exp.keys() | act.keys()):
            if k not in exp or k not in act:
                out.append(f"{where}.{k}: {'missing in golden' if k not in exp else 'gone'}")
            else:
                compare(exp[k], act[k], f"{where}.{k}", out)
    elif isinstance(exp, list) and isinstance(act, list):
        if len(exp) != len(act):
            out.append(f"{where}: {len(exp)} items expected, got {len(act)}")
        for i, (e, a) in enumerate(zip(exp, act, strict=False)):
            compare(e, a, f"{where}[{i}]", out)
    elif (
        isinstance(exp, float | int) and isinstance(act, float | int) and not isinstance(exp, bool)
    ):
        if abs(exp - act) > REL * max(1.0, abs(exp)):
            out.append(f"{where}: expected {exp!r}, got {act!r}")
    elif exp != act:
        out.append(f"{where}: expected {exp!r}, got {act!r}")


def _is_num(x: object) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool)


def r(x: float | None, nd: int = 6) -> float | None:
    return None if x is None else round(float(x), nd)


@pytest.mark.parametrize("name", STRATEGIES)
def test_strategy_results_are_stable(name: str, frames: dict[Timeframe, pd.DataFrame]) -> None:
    strategy = registry.strategies.create(name)
    plan = TimeframePlan.for_strategy(strategy, D1)
    use = {tf: frames[tf] for tf in plan.all}
    result = Backtester(EngineConfig()).run(strategy, [(SYNTH, use)], timeframe=plan.primary)
    summary = result.summary()
    actual = {
        "strategy": name,
        "params": strategy.params.model_dump(mode="json"),
        "timeframe": plan.primary.value,
        "bars": result.bars,
        "summary": {k: (r(v) if isinstance(v, float) else v) for k, v in summary.items()},
        "trades": [
            {
                "side": t.side.value,
                "qty": t.quantity,
                "entry_time": t.entry_time.isoformat(),
                "entry_price": r(t.entry_price),
                "exit_time": t.exit_time.isoformat(),
                "exit_price": r(t.exit_price),
                "exit_reason": t.exit_reason.value,
                "costs": r(t.costs.total),
                "net_pnl": r(t.net_pnl, 4),
                "bars_held": t.bars_held,
            }
            for t in result.trades
        ],
        "equity_tail": [r(v, 4) for v in result.equity.tail(5)],
    }
    check(f"strategy_{name}", actual)


def test_goldens_are_not_empty() -> None:
    """A golden with no trades would pin nothing."""
    if UPDATE:
        pytest.skip("regenerating")
    for name in STRATEGIES:
        data = json.loads((DATA / f"strategy_{name}.json").read_text())
        assert data["trades"], f"{name}: the golden run made no trades"


def test_indicator_values_are_stable(frames: dict[Timeframe, pd.DataFrame]) -> None:
    bars = frames[D1]
    out: dict[str, Any] = {}
    for spec in (
        ("sma", {"length": 20}),
        ("ema", {"length": 20}),
        ("rsi", {"length": 14}),
        ("atr", {"length": 14}),
    ):
        ind = registry.indicators.create(spec[0], spec[1])
        res = ind.compute(bars)
        col = res.iloc[:, 0] if isinstance(res, pd.DataFrame) else res
        vals = col.dropna()
        out[f"{spec[0]}{spec[1]['length']}"] = {
            "n": len(vals),
            "first": r(vals.iloc[0]),
            "last": r(vals.iloc[-1]),
            "sum": r(vals.sum(), 4),
            "sample": [r(v) for v in vals.iloc[:: max(1, len(vals) // 12)]],
        }
    check("indicators", out)


def test_pattern_detections_are_stable(frames: dict[Timeframe, pd.DataFrame]) -> None:
    bars = frames[D1]
    out: dict[str, Any] = {}
    for det in select_detectors():
        events = det.detect(bars)
        out[det.name] = {
            "count": len(events),
            "first": [
                {
                    "ts": pd.Timestamp(e.timestamp).isoformat(),
                    "direction": getattr(e.direction, "value", str(e.direction)),
                    "confidence": r(e.confidence, 4),
                }
                for e in events[:5]
            ],
        }
    check("patterns", out)
