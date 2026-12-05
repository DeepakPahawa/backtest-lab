"""Monte Carlo, parameter stability, walk-forward summary and the overfit flags."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from backtestlab.experiments.optimise import Trial, pick_best
from backtestlab.experiments.robustness import (
    assess,
    max_drawdown_pct,
    monte_carlo,
    pick_axes,
    stability,
    walk_forward_summary,
)
from backtestlab.experiments.spec import Thresholds

# --------------------------------------------------------------------------- Monte Carlo


def test_max_drawdown_by_hand() -> None:
    # 1000 -> 1100 -> 900 -> 950: peak 1100, trough 900
    assert max_drawdown_pct(np.array([100.0, -200.0, 50.0]), 1000.0) == pytest.approx(
        100 * 200 / 1100
    )
    assert max_drawdown_pct(np.array([10.0, 10.0]), 1000.0) == 0.0


def test_monte_carlo_distribution_properties() -> None:
    pnl = [100.0, -50.0, 80.0, -120.0, 60.0, -30.0, 90.0, -70.0, 40.0, -20.0] * 4
    mc = monte_carlo(pnl, 10_000.0, runs=500, seed=3)
    assert mc is not None
    assert mc["total_pnl"] == pytest.approx(sum(pnl))
    assert mc["dd_p50_pct"] <= mc["dd_p95_pct"] <= mc["dd_p99_pct"] <= mc["dd_max_pct"]
    assert mc["actual_dd_pct"] == pytest.approx(max_drawdown_pct(np.array(pnl), 10_000.0))
    assert 0 <= mc["actual_percentile"] <= 100
    again = monte_carlo(pnl, 10_000.0, runs=500, seed=3)
    assert again == mc  # seeded
    assert monte_carlo(pnl, 10_000.0, runs=500, seed=4) != mc


def test_monte_carlo_orders_matter_only_through_the_path() -> None:
    # alternating win / loss is a very smooth path; clustered runs (what most shuffles give)
    # draw down further, so the real order ranks as lucky
    lucky = [50.0, -40.0] * 10
    mc = monte_carlo(lucky, 1_000.0, runs=400, seed=1)
    assert mc is not None
    assert mc["actual_percentile"] < 10
    assert mc["dd_p50_pct"] > mc["actual_dd_pct"]
    # the same trades in a clustered order are near the worst case
    clustered = monte_carlo([50.0] * 10 + [-40.0] * 10, 1_000.0, runs=400, seed=1)
    assert clustered is not None
    assert clustered["actual_percentile"] > 90
    assert clustered["dd_max_pct"] >= clustered["actual_dd_pct"]


def test_monte_carlo_needs_trades() -> None:
    assert monte_carlo([1.0, -1.0], 1000.0) is None
    assert monte_carlo([1.0] * 10, 0.0) is None


# --------------------------------------------------------------------------- stability


def _trials(fn: Any, xs: list[int], ys: list[int]) -> list[Trial]:
    out = []
    for x in xs:
        for y in ys:
            score = fn(x, y)
            out.append(Trial({"x": x, "y": y}, {"trades": 50}, score, True))
    return out


def test_plateau_is_stable_and_spike_is_not() -> None:
    xs, ys = [1, 2, 3, 4, 5], [10, 20, 30]
    plateau = _trials(lambda x, y: 10.0 - abs(x - 3) - abs(y - 20) / 10, xs, ys)
    spike = _trials(lambda x, y: 10.0 if (x, y) == (3, 20) else -1.0, xs, ys)
    for trials, expect_stable in ((plateau, True), (spike, False)):
        best = pick_best(trials)
        axes = pick_axes(trials)
        assert axes == ["x", "y"]
        st = stability(trials, best, "expectancy", axes)
        assert st is not None
        assert st["best"] == [2, 1]
        assert st["cells_tried"] == 15
        assert (st["neighbour_ratio"] > 0.7) is expect_stable
        assert st["z"][1][2] == best.score if best else False


def test_stability_one_axis_and_empty() -> None:
    trials = [Trial({"x": x}, {"trades": 9}, float(x), True) for x in (1, 2, 3)]
    st = stability(trials, pick_best(trials), "expectancy", ["x"])
    assert st is not None
    assert st["y"] == [None]
    assert stability([], None, "expectancy", ["x"]) is None
    assert pick_axes([Trial({}, {}, 1.0, True)]) == []


def test_stability_uses_edge_for_profit_factor() -> None:
    # PF 1.1 beside a best of 1.5 is a 20% edge ratio, not 73%
    trials = [
        Trial({"x": 1}, {"trades": 9}, 1.1, True),
        Trial({"x": 2}, {"trades": 9}, 1.5, True),
        Trial({"x": 3}, {"trades": 9}, 1.1, True),
    ]
    st = stability(trials, pick_best(trials), "profit_factor", ["x"])
    assert st is not None
    assert st["neighbour_ratio"] == pytest.approx(0.2)


# --------------------------------------------------------------------------- walk-forward


def test_walk_forward_summary() -> None:
    windows: list[dict[str, Any]] = [
        {"is_score": 100.0, "oos_score": 60.0, "oos_trades": 10},
        {"is_score": 80.0, "oos_score": -20.0, "oos_trades": 8},
        {"is_score": 90.0, "oos_score": None, "oos_trades": 0},
    ]
    s = walk_forward_summary(windows, {"expectancy": 30.0, "trades": 18}, "expectancy")
    assert s["windows"] == 3
    assert s["traded_windows"] == 2
    assert s["efficiency"] == pytest.approx(30 / 90)
    assert s["consistency"] == pytest.approx(0.5)
    empty = walk_forward_summary([], {"trades": 0}, "expectancy")
    assert empty["efficiency"] is None
    assert empty["consistency"] is None


# --------------------------------------------------------------------------- flags


def stats(trades: int, sr: float | None, exp: float | None, **kw: Any) -> dict[str, Any]:
    decided = trades
    return {
        "trades": trades,
        "successes": round(decided * (sr or 0) / 100),
        "failures": decided - round(decided * (sr or 0) / 100),
        "success_rate": sr,
        "expectancy": exp,
        **kw,
    }


def run(is_s: dict[str, Any], oos_s: dict[str, Any], **kw: Any) -> tuple[list[str], str]:
    flags, verdict = assess(
        is_stats=is_s,
        oos_stats=oos_s,
        objective="expectancy",
        min_trades=30,
        thresholds=Thresholds(),
        **kw,
    )
    return [f.code for f in flags], verdict


def test_robust_when_nothing_is_wrong() -> None:
    codes, verdict = run(stats(80, 58, 100), stats(60, 55, 80))
    assert codes == []
    assert verdict == "ROBUST"


def test_sharp_oos_success_drop_is_overfit() -> None:
    codes, verdict = run(stats(80, 70, 100), stats(60, 40, 20))
    assert "oos_success_drop" in codes
    assert verdict == "OVERFIT"


def test_drop_just_under_the_limit_is_not_flagged() -> None:
    codes, _ = run(stats(80, 60, 100), stats(60, 46, 80))
    assert "oos_success_drop" not in codes


def test_edge_lost_out_of_sample() -> None:
    codes, verdict = run(stats(80, 60, 100), stats(60, 58, -5))
    assert "oos_edge_lost" in codes
    assert verdict == "OVERFIT"


def test_low_sample_oos_is_flagged_and_caps_the_verdict() -> None:
    codes, verdict = run(stats(80, 60, 100), stats(12, 58, 30))
    assert "low_sample_oos" in codes
    assert verdict == "LOW SAMPLE"


def test_drop_with_too_few_oos_trades_stays_low_sample() -> None:
    codes, verdict = run(stats(80, 80, 100), stats(6, 33, 10))
    assert {"oos_success_drop", "low_sample_oos"} <= set(codes)
    assert verdict == "LOW SAMPLE"


def test_no_trades() -> None:
    assert run(stats(0, None, None), stats(50, 50, 10))[1] == "NO TRADES"
    assert run(stats(50, 50, 10), stats(0, None, None))[1] == "NO TRADES"


def test_no_edge_and_no_eligible_params() -> None:
    codes, verdict = run(stats(80, 40, -10), stats(60, 41, -12), no_eligible=True)
    assert {"no_edge", "no_eligible_params"} <= set(codes)
    assert verdict == "CAUTION"


def test_walk_forward_stability_and_monte_carlo_flags() -> None:
    codes, verdict = run(
        stats(80, 60, 100),
        stats(60, 58, 90),
        wfa={"efficiency": 0.2, "consistency": 0.25},
        stab={"neighbour_ratio": 0.1},
        mc={"dd_p95_pct": 55.0},
    )
    assert {"wfa_low_efficiency", "wfa_inconsistent", "unstable_params", "mc_drawdown_risk"} <= set(
        codes
    )
    assert verdict == "OVERFIT"  # low walk-forward efficiency is overfit-class
    codes, verdict = run(
        stats(80, 60, 100),
        stats(60, 58, 90),
        wfa={"efficiency": 0.9, "consistency": 0.9},
        stab={"neighbour_ratio": 0.2},
    )
    assert codes == ["unstable_params"]
    assert verdict == "CAUTION"
