"""Stock Trend Plan exits come from the strategy: stop, trail, target, rule and time exits."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd

from backtestlab.core import registry
from backtestlab.services.etf_topn import Charges
from backtestlab.services.etf_trend_plan import Panel, TrendPlanRequest, simulate
from backtestlab.services.trend_exits import ExitPlan, Tracker
from backtestlab.services.trend_options import build_strategy

NO_COSTS = Charges(None)


def _panel(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    plan: ExitPlan,
    *,
    signal_at: int = 0,
    exit_at: int | None = None,
    atr: float = 2.0,
) -> Panel:
    n = len(opens)
    entry = np.zeros((n, 1), bool)
    entry[signal_at, 0] = True
    sig = np.zeros((n, 1), bool)
    if exit_at is not None:
        sig[exit_at, 0] = True
    o = np.array(opens, float).reshape(-1, 1)
    return Panel(
        dates=pd.bdate_range("2024-01-01", periods=n),
        symbols=["A"],
        open=o,
        high=np.array(highs, float).reshape(-1, 1),
        close=o.copy(),
        turnover=np.full((n, 1), 1e6),
        entry=entry,
        nifty_close=np.full(n, 100.0),
        classes={"A": "IT"},
        kinds={},
        missing=[],
        equity_flags=[True],
        plan=plan,
        low=np.array(lows, float).reshape(-1, 1),
        exit_signal=sig,
        atr={14: np.full((n, 1), atr)},
    )


def _run(panel: Panel) -> dict[str, Any]:
    req = TrendPlanRequest(capital=100_000, position_pct=100, nifty_filter=False, costs=False)
    trades: list[dict[str, Any]] = simulate(panel, req, [0], NO_COSTS, 0, len(panel.dates))[
        "trades"
    ]
    return trades[0]


STOP = ExitPlan(stop_atr=(2.0, 14))  # entry 100, ATR 2 -> stop 96


def test_stop_fills_at_the_stop_inside_the_session() -> None:
    opens = [100, 100, 99, 98]
    t = _run(_panel(opens, [101, 101, 100, 99], [99, 99, 95, 97], STOP))
    assert (t["exit_price"], t["exit_reason"], t["status"]) == (96.0, "Stop-loss hit", "LOSS")
    assert t["stop_price"] == 96.0
    assert t["target_price"] is None


def test_gap_below_the_stop_fills_at_the_open() -> None:
    t = _run(_panel([100, 100, 100, 90], [101, 101, 101, 91], [99, 99, 99, 89], STOP))
    assert t["exit_price"] == 90.0
    assert "gap down" in t["exit_reason"]


def test_stop_is_live_on_the_buy_day() -> None:
    # signal on day 0, buy at day 1's open (100), the same session trades down through 96
    t = _run(_panel([100, 100, 100], [101, 101, 100], [99, 95, 99], STOP))
    assert (t["entry_date"], t["exit_date"]) == ("2024-01-02", "2024-01-02")
    assert t["exit_price"] == 96.0


def test_trailing_stop_only_rises_and_applies_from_the_next_session() -> None:
    plan = ExitPlan(trail_atr=(1.5, 14))  # best high - 3
    # buy 100 on day 1; highs 110 on day 2 -> trail 107 from day 3; day 3 low 106 stops out
    t = _run(
        _panel([100, 100, 104, 108, 108], [101, 102, 110, 109, 109], [99, 99, 103, 106, 99], plan)
    )
    assert t["exit_price"] == 107.0
    assert t["exit_reason"] == "Trailing stop hit"
    assert t["status"] == "WIN"


def test_rule_exit_sells_at_the_next_open() -> None:
    plan = ExitPlan(stop_atr=(5.0, 14), on_signal=True)
    t = _run(
        _panel(
            [100, 100, 103, 105, 107],
            [101, 104, 106, 108, 109],
            [99, 99, 102, 104, 106],
            plan,
            exit_at=2,
        )
    )
    assert t["exit_price"] == 105.0  # day 3's open, after the day-2 close signal
    assert t["exit_reason"].startswith("Trend / rule exit")


def test_time_exit_counts_sessions_from_the_buy() -> None:
    plan = ExitPlan(stop_atr=(5.0, 14), time_bars=2)
    opens = [100, 100, 101, 102, 103, 104]
    t = _run(_panel(opens, [h + 1 for h in opens], [o - 1 for o in opens], plan))
    assert t["exit_reason"] == "Time exit after 2 sessions"
    assert t["exit_price"] == 102.0  # bought day 1, held days 1-2, sold at day 3's open


def test_target_is_not_hit_on_the_buy_day_and_loses_a_tie_to_the_stop() -> None:
    plan = ExitPlan(stop_atr=(2.0, 14), target_pct=3.0)
    t = _run(_panel([100, 100, 100], [101, 120, 100], [99, 99, 99], plan))  # day 1 high 120
    assert t["status"] == "OPEN"  # target ignored on the buy day
    tie = _run(_panel([100, 100, 100, 100], [101, 101, 105, 100], [99, 99, 90, 99], plan))
    assert tie["exit_reason"] == "Stop-loss hit"


def test_missed_signal_is_replayed_with_the_same_exits() -> None:
    n = 6
    base = _panel([100] * n, [101] * n, [99] * n, STOP)
    base.symbols, base.classes = ["A", "B"], {"A": "IT", "B": "IT"}
    base.equity_flags = [True, True]
    for name in ("open", "high", "close", "low", "turnover", "exit_signal"):
        a = getattr(base, name)
        setattr(base, name, np.column_stack([a, a]))
    base.entry = np.zeros((n, 2), bool)
    base.entry[0] = True  # both signal; one slot, so B (less traded) is missed
    base.turnover[:, 1] = 5e5
    base.atr = {14: np.full((n, 2), 2.0)}
    assert base.low is not None
    base.low[3, 1] = 90  # B would have been stopped out on day 3
    req = TrendPlanRequest(capital=100_000, position_pct=100, nifty_filter=False, costs=False)
    rows = simulate(base, req, [0, 1], NO_COSTS, 0, n)["trades"]
    missed = next(r for r in rows if r["status"] == "MISSED")
    assert missed["exit_reason"] == "Stop-loss hit"
    assert missed["exit_price"] == 96.0
    assert "would have exited" in missed["reason"]


def test_plan_from_the_stock_strategy() -> None:
    plan = ExitPlan.from_strategy(build_strategy("stock_trend_income", {}))
    assert plan.stop_atr == (2.5, 14)
    assert plan.trail_atr == (3.0, 14)
    assert plan.time_bars == 120
    assert plan.on_signal
    assert plan.has_stop
    assert plan.atr_lengths == (14,)


def test_etf_income_target_plan_has_no_stop() -> None:
    plan = ExitPlan.from_strategy(build_strategy("etf_income", {"target_pct": 3}))
    assert plan.target_pct == 3.0
    assert not plan.has_stop


def test_tracker_never_uses_the_future() -> None:
    panel = _panel([100, 100, 100], [101, 101, 101], [99, 99, 99], STOP)
    panel.atr[14][1:, 0] = 50.0  # ATR after the signal bar must not move the stop
    tr = Tracker(STOP, panel, 0, 1, 100.0, 0)
    assert tr.stop == 96.0
    assert "stock_trend_income" in registry.strategies.names()


def test_stock_plan_end_to_end_applies_the_strategys_exits(monkeypatch: Any) -> None:
    """``run_stock_trend_plan`` on synthetic stocks: ATR / exit arrays reach the simulator."""
    from types import SimpleNamespace

    from backtestlab.core.timeframe import Timeframe
    from backtestlab.sdk.testing import synthetic_frames
    from backtestlab.services import stock_trend_plan as svc

    d1 = Timeframe.D1
    frames = {
        sym: synthetic_frames(d1, seed=seed, cycle_bars=300, cycle_amp=0.15)[d1]
        for sym, seed in (("AAA", 3), ("BBB", 5))
    }
    ctx = SimpleNamespace(
        store=SimpleNamespace(
            series_info=lambda key, _base: SimpleNamespace(instrument=key.split(":")[1])
        ),
        loader=SimpleNamespace(load=lambda sym, *_a: frames[sym]),
        settings=SimpleNamespace(data_dir=None),
    )
    nifty = pd.Series(100.0, index=pd.DatetimeIndex(frames["AAA"].index).tz_localize(None))
    monkeypatch.setattr(svc, "get_ctx", lambda: ctx)
    monkeypatch.setattr(
        svc, "_rows", lambda _c: [{"symbol": s, "sector": "IT"} for s in sorted(frames)]
    )
    monkeypatch.setattr(svc, "_nifty_series", lambda _c: nifty)
    svc._panel.cache_clear()
    loose = {
        "trend_fast": 20,
        "trend_slow": 100,
        "mom_len": 63,
        "breakout_len": 20,
        "vol_mult": 1.0,
    }
    req = svc.StockTrendPlanRequest(
        strategy_params=loose, position_pct=50, nifty_filter=False, costs=False
    )
    res = svc.run_stock_trend_plan(req)
    assert res["has_stop"]
    assert any(e.startswith("AtrStop") for e in res["exits"])
    closed = [t for t in res["trades"] if t["status"] in ("WIN", "LOSS")]
    assert closed
    assert {t["exit_reason"] for t in closed} <= {
        "Stop-loss hit",
        "Stop-loss (gap down)",
        "Trailing stop hit",
        "Trailing stop (gap down)",
        "Trend / rule exit (sell at next open)",
        "Time exit after 120 sessions",
    }
    bad = [t for t in res["trades"] if t["taken"] and t["entry_date"] and t["stop_price"] is None]
    assert not bad, f"no stop on {bad[0]['symbol']} {bad[0]['entry_date']}"


# ---------------------------------------------------------------- limit entries, level stops


def _limit_panel(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    plan: ExitPlan,
    *,
    limit: float | None = None,
    bars: int = 3,
    stop: float | None = None,
) -> Panel:
    from dataclasses import replace

    p = _panel(opens, highs, lows, plan)
    n = len(opens)
    return replace(
        p,
        limit=None if limit is None else np.full((n, 1), limit),
        limit_bars=bars,
        stop_level=None if stop is None else np.full((n, 1), stop),
    )


LEVEL = ExitPlan(stop_level=True, target_rr=2.0)


def test_limit_fills_at_the_limit_when_the_low_reaches_it() -> None:
    # signal day 0, limit 98: day 1 low 99 misses, day 2 low 97 fills at 98
    t = _run(_limit_panel([100, 100, 100, 100], [101] * 4, [99, 99, 97, 99], STOP, limit=98))
    assert (t["entry_date"], t["entry_price"], t["status"]) == ("2024-01-03", 98.0, "OPEN")


def test_limit_fills_at_the_open_when_it_opens_below() -> None:
    t = _run(_limit_panel([100, 97, 97], [101, 98, 98], [99, 96.5, 96.5], STOP, limit=98))
    assert (t["entry_date"], t["entry_price"]) == ("2024-01-02", 97.0)


def test_limit_lapses_after_its_sessions() -> None:
    t = _run(_limit_panel([100] * 5, [101] * 5, [99] * 5, STOP, limit=98, bars=2))
    assert (t["status"], t["reason"]) == ("MISSED", "Limit not reached in 2 sessions")
    assert t["entry_date"] is None


def test_level_stop_and_rr_target_are_set_from_the_signal_bar() -> None:
    # buy at 100, stop level 95 -> risk 5, 2R target 110 (hit on day 3)
    t = _run(
        _limit_panel([100, 100, 104, 108], [101, 101, 106, 111], [99, 99, 103, 107], LEVEL, stop=95)
    )
    assert (t["stop_price"], t["target_price"]) == (95.0, 110.0)
    assert (t["exit_price"], t["exit_reason"]) == (110.0, "Target hit")
    assert LEVEL.has_stop


def test_a_buy_opening_at_or_below_the_level_stop_is_cancelled() -> None:
    t = _run(_limit_panel([100, 94, 94], [101, 95, 95], [99, 93, 93], LEVEL, stop=95))
    assert (t["status"], t["reason"]) == ("MISSED", "Opened at or below the stop: buy cancelled")


def test_limit_fill_rule() -> None:
    from backtestlab.services.etf_trend_plan import limit_fill

    assert limit_fill(100, 98, 98) is None  # a bare touch of the limit is no fill
    assert limit_fill(100, 99, None) == 100  # market order: the open
    assert limit_fill(97, 96, 98) == 97  # opens below the limit: the open
    assert limit_fill(100, 97, 98) == 98  # trades down to it: the limit
    assert limit_fill(100, 99, 98) is None  # never reached


def test_plan_reads_the_level_stop_from_a_strategy() -> None:
    plan = ExitPlan.from_strategy(build_strategy("stock_fvg_limit", {}))
    assert plan.stop_level
    assert (plan.target_rr, plan.time_bars) == (2.0, 60)
    assert plan.labels[0].startswith("Stop-loss at FVG(")
