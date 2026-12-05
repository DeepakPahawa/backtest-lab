"""Success rate, Wilson interval, trade / equity statistics, leaderboards."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backtestlab.results import metrics as m
from backtestlab.results.benchmarks import benchmark_metrics, choose_index
from backtestlab.results.leaderboard import leaderboard, matrix


def _trades(pnls: list[float], outcomes: list[str] | None = None, **cols: Any) -> pd.DataFrame:
    n = len(pnls)
    start = pd.Timestamp("2024-01-01 09:15", tz="Asia/Kolkata")
    df = pd.DataFrame(
        {
            "net_pnl": pnls,
            "gross_pnl": [p + 10 for p in pnls],
            "costs": [10.0] * n,
            "return_pct": [p / 1000 for p in pnls],
            "r_multiple": [p / 100 for p in pnls],
            "bars_held": [3] * n,
            "entry_time": [start + pd.Timedelta(days=2 * i) for i in range(n)],
            "exit_time": [start + pd.Timedelta(days=2 * i + 1) for i in range(n)],
            "outcome": outcomes
            or ["SUCCESS" if p > 0 else "FAILURE" if p < 0 else "BREAKEVEN" for p in pnls],
            "symbol": ["A"] * n,
            "strategy": ["s1"] * n,
        }
    )
    for k, v in cols.items():
        df[k] = v
    return df


def test_wilson_interval_known_values() -> None:
    lo, hi = m.wilson_interval(8, 10)  # type: ignore[misc]
    assert lo == pytest.approx(49.02, abs=0.01)
    assert hi == pytest.approx(94.33, abs=0.01)
    assert m.wilson_interval(0, 0) is None
    lo0, hi0 = m.wilson_interval(0, 5)  # type: ignore[misc]
    assert lo0 == 0.0
    assert 0 < hi0 < 60
    lo1, hi1 = m.wilson_interval(5, 5)  # type: ignore[misc]
    assert hi1 == pytest.approx(100.0)
    assert lo1 > 40


def test_trade_stats_success_rate_excludes_breakevens() -> None:
    s = m.trade_stats(_trades([100, 200, -50, 0, -150]))
    assert s["trades"] == 5
    assert (s["successes"], s["failures"], s["breakevens"]) == (2, 2, 1)
    assert s["success_rate"] == pytest.approx(50.0)
    assert s["success_rate_low"] < 50 < s["success_rate_high"]
    assert s["confidence"] == "low confidence"
    assert s["avg_win"] == pytest.approx(150)
    assert s["avg_loss"] == pytest.approx(-100)
    assert s["payoff_ratio"] == pytest.approx(1.5)
    assert s["profit_factor"] == pytest.approx(300 / 200)
    assert s["expectancy"] == pytest.approx(20)
    assert s["expectancy_r"] == pytest.approx(0.2)
    assert s["best_trade"] == 200
    assert s["worst_trade"] == -150


def test_outcomes_drive_success_rate_not_pnl() -> None:
    s = m.trade_stats(_trades([100, 50, -10], outcomes=["SUCCESS", "FAILURE", "FAILURE"]))
    assert s["success_rate"] == pytest.approx(100 / 3)
    assert s["wins"] == 2  # by sign of net P&L


def test_streaks_and_confidence() -> None:
    s = m.trade_stats(_trades([1, 2, 3, -1, -1, 0, -1, 4]))
    assert s["longest_win_streak"] == 3
    assert s["longest_loss_streak"] == 2
    many = m.trade_stats(_trades([1.0] * 20 + [-1.0] * 10))
    assert many["confidence"] == "ok"
    assert m.trade_stats(_trades([]))["success_rate"] is None


def test_exposure_merges_overlaps_and_averages_symbols() -> None:
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    df = pd.DataFrame(
        {
            "entry_time": [t0, t0 + pd.Timedelta(days=1), t0],
            "exit_time": [
                t0 + pd.Timedelta(days=2),
                t0 + pd.Timedelta(days=3),
                t0 + pd.Timedelta(days=1),
            ],
            "symbol": ["A", "A", "B"],
        }
    )
    span = (t0, t0 + pd.Timedelta(days=10))
    assert m.exposure_pct(df, span) == pytest.approx(100 * (3 + 1) / (10 * 2))


def test_equity_stats() -> None:
    idx = pd.bdate_range("2022-01-03", periods=505, tz="Asia/Kolkata")
    rng = np.random.default_rng(0)
    eq = pd.Series(100_000 * np.cumprod(1 + rng.normal(0.0005, 0.01, len(idx))), index=idx)
    s = m.equity_stats(eq, 100_000)
    assert s["total_return_pct"] == pytest.approx(100 * (eq.iloc[-1] / 100_000 - 1))
    years = (idx[-1] - idx[0]).days / 365.25
    assert s["cagr_pct"] == pytest.approx(100 * ((eq.iloc[-1] / 1e5) ** (1 / years) - 1))
    dd = (eq / eq.cummax() - 1).min() * 100
    assert s["max_drawdown_pct"] == pytest.approx(dd)
    rets = pd.concat([pd.Series([1e5]), eq.reset_index(drop=True)]).pct_change().dropna()
    assert s["sharpe"] == pytest.approx(rets.mean() / rets.std() * math.sqrt(252))
    assert s["sortino"] is not None
    assert s["calmar"] == pytest.approx(s["cagr_pct"] / -dd)


def test_intraday_equity_is_sampled_daily() -> None:
    idx = pd.date_range("2024-01-01 09:15", periods=20, freq="1h", tz="Asia/Kolkata")
    eq = pd.Series(np.arange(20, dtype=float) + 100, index=idx)
    daily = m.daily_equity(eq)
    assert daily.tolist() == [114.0, 119.0]  # last bar of each IST day
    assert m.periods_per_year(pd.date_range("2024-01-01", periods=10, freq="W")) == 52


def test_grouped_stats_and_year() -> None:
    df = _trades([10, -5, 7, 3], industry=["Pharma", "Pharma", "IT", None])
    g = m.grouped_stats(df, ["industry"])
    assert set(g["industry"]) == {"Pharma", "IT", "(none)"}
    assert m.grouped_stats(df, ["year"])["year"].tolist() == [2024]
    with pytest.raises(ValueError, match="Cannot group"):
        m.grouped_stats(df, ["bogus"])


def test_leaderboard_ranks_and_matrix() -> None:
    a = _trades([10, 10, -1], industry=["Pharma"] * 3, timeframe=["4H"] * 3)
    b = _trades([-10, 5, -1], industry=["Pharma"] * 3, timeframe=["4H"] * 3)
    b["strategy"] = "s2"
    both = pd.concat([a, b], ignore_index=True)
    board = leaderboard(both, ["industry", "timeframe"])
    assert board["strategy"].tolist() == ["s1", "s2"]
    assert board.loc[0, "success_rate"] == pytest.approx(200 / 3)
    by_exp = leaderboard(both, ["industry"], sort_by="expectancy")
    assert by_exp.iloc[0]["strategy"] == "s1"
    assert leaderboard(both, ["industry"], min_trades=4).empty
    mx = matrix(both, ["industry", "timeframe"], value="expectancy")
    assert mx.loc["s2", "Pharma / 4H"] == pytest.approx(-2)
    with pytest.raises(ValueError, match="Cannot sort"):
        leaderboard(both, sort_by="nope")


def test_benchmarks() -> None:
    members = {"NIFTY PHARMA": ["SUNPHARMA", "CIPLA"], "NIFTY IT": ["TCS", "INFY"]}
    assert choose_index(["SUNPHARMA", "CIPLA"], members.get) == "NIFTY PHARMA"
    assert choose_index(["SUNPHARMA", "TCS"], members.get) == "NIFTY 50"
    idx = pd.date_range("2024-01-01", periods=5, freq="D", tz="Asia/Kolkata")
    closes = {"A": pd.Series([100, 101, 102, 103, 110.0], index=idx)}
    nifty = pd.Series([200, 200, 210, 220, 220.0], index=idx)
    out = benchmark_metrics(
        closes, "NIFTY 50", nifty, "2024-01-02", "2024-01-05", strategy_return_pct=5.0
    )
    assert out["benchmark_bh_return_pct"] == pytest.approx(110 / 101 * 100 - 100)
    assert out["benchmark_index_return_pct"] == pytest.approx(10.0)
    assert out["benchmark_excess_vs_index_pct"] == pytest.approx(-5.0)
