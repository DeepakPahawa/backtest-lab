"""ETF Trend Plan: next-open fills, +target exits, one fund so unfunded signals are missed."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from backtestlab.services.etf_topn import Charges
from backtestlab.services.etf_trend_plan import Panel, TrendPlanRequest, simulate

NO_COSTS = Charges(None)


def _panel(opens: list[list[float]], highs: list[list[float]], entry: list[list[int]]) -> Panel:
    o = np.array(opens, dtype=float)
    names = [chr(65 + i) for i in range(o.shape[1])]
    return Panel(
        dates=pd.bdate_range("2024-01-01", periods=o.shape[0]),
        symbols=names,
        open=o,
        high=np.array(highs, dtype=float),
        close=o.copy(),
        turnover=np.full(o.shape, 1e6),
        entry=np.array(entry, dtype=bool),
        nifty_close=np.full(o.shape[0], 100.0),
        classes={n: "EQUITY" for n in names},
        kinds={n: "" for n in names},
        missing=[],
    )


def _run(panel: Panel, **kw: Any) -> dict[str, Any]:
    req = TrendPlanRequest(nifty_filter=False, **kw)
    return simulate(panel, req, list(range(len(panel.symbols))), NO_COSTS, 0, len(panel.dates))


def test_buy_next_open_and_sell_at_target_after_buy_day() -> None:
    p = _panel(
        [[10], [10], [10], [10]],
        [[10], [99], [10.6], [10]],  # day 1 high is huge but it is the buy day: ignored
        [[1], [0], [0], [0]],
    )
    res = _run(p, capital=1000, position_pct=100, target_pct=5)
    (t,) = [t for t in res["trades"] if t["taken"]]
    assert t["entry_date"] == "2024-01-02"
    assert t["entry_price"] == 10
    assert t["exit_date"] == "2024-01-03"
    assert t["exit_price"] == 10.5
    assert t["status"] == "WIN"
    assert res["summary"]["final_value"] == 1049.5  # 99 units (fee headroom) x 0.5


def test_gap_above_target_fills_at_open() -> None:
    p = _panel([[10], [10], [11]], [[10], [10], [11]], [[1], [0], [0]])
    res = _run(p, capital=1000, target_pct=5)
    (t,) = [t for t in res["trades"] if t["taken"]]
    assert t["exit_price"] == 11


def test_second_signal_without_cash_is_missed() -> None:
    p = _panel(
        [[10, 20], [10, 20], [10, 20], [10, 20]],
        [[10, 20]] * 4,
        [[1, 1], [0, 0], [0, 0], [0, 0]],
    )
    res = _run(p, capital=1000, position_pct=100, target_pct=5)
    taken = [t for t in res["trades"] if t["taken"]]
    missed = [t for t in res["trades"] if t["status"] == "MISSED"]
    assert len(taken) == 1
    assert len(missed) == 1
    assert missed[0]["reason"].startswith("All slots full (max 1 open)")
    assert res["summary"]["missed"] == 1


def test_half_size_takes_two_signals() -> None:
    p = _panel([[10, 20]] * 3, [[10, 20]] * 3, [[1, 1], [0, 0], [0, 0]])
    res = _run(p, capital=1000, position_pct=50, target_pct=5)
    assert len([t for t in res["trades"] if t["taken"]]) == 2


def test_nifty_below_sma_blocks_signal() -> None:
    p = _panel([[10]] * 6, [[10]] * 6, [[1]] + [[0]] * 5)
    p.nifty_close = np.array([100, 99, 98, 97, 96, 95], dtype=float)  # falling: never above SMA
    req = TrendPlanRequest(nifty_filter=True, nifty_sma=2)
    res = simulate(p, req, [0], NO_COSTS, 0, 6)
    assert res["trades"] == []


def test_slots_cap_open_trades_and_pool_columns() -> None:
    # four ETFs signal together at 33.33%: only 3 slots, the fourth is missed
    n = 4
    p = _panel([[10] * n] * 3, [[10] * n] * 3, [[1] * n, [0] * n, [0] * n])
    res = _run(p, capital=900, position_pct=33.33, target_pct=5)
    taken = [t for t in res["trades"] if t["taken"]]
    missed = [t for t in res["trades"] if t["status"] == "MISSED"]
    assert len(taken) == 3
    assert len(missed) == 1
    assert missed[0]["reason"].startswith("All slots full (max 3 open)")
    assert taken[0]["pool_before"] == 900
    assert taken[0]["pool_after"] == 900  # still open: the latest fund value (flat prices)
    assert missed[0]["pool_before"] == 900
    assert missed[0]["pool_after"] == 900


def test_slot_frees_after_close() -> None:
    p = _panel(
        [[10, 10], [10, 10], [10, 10], [10, 10], [10, 10]],
        [[10, 10], [10, 10], [10.6, 10], [10, 10], [10, 10]],  # A hits +5% on day 2
        [[1, 0], [0, 0], [0, 0], [0, 1], [0, 0]],  # B signals on day 3, after A closed
    )
    res = _run(p, capital=1000, position_pct=100, target_pct=5)
    taken = [t for t in res["trades"] if t["taken"]]
    assert [t["symbol"] for t in taken] == ["A", "B"]
    assert taken[0]["pool_after"] > 1000
    assert taken[1]["pool_before"] == taken[0]["pool_after"]


def test_trades_carry_the_fair_value_gap_behind_the_signal() -> None:
    from backtestlab.services.fvg_gap import GAP_KEYS, attach_gaps

    p = _panel([[10], [10], [10], [10]], [[10], [99], [10.6], [10]], [[1], [0], [0], [0]])
    day = float(np.datetime64("2023-12-27", "D").astype("int64"))
    gap = {k: np.full((4, 1), np.nan) for k in GAP_KEYS}
    for k, v in (("c1", day), ("c2", day + 1), ("c3", day + 2), ("top", 9.5), ("bottom", 9.0)):
        gap[k][0, 0] = v  # known on the signal day only
    p.gap = gap
    res = _run(p, capital=1000, position_pct=100, target_pct=5)
    attach_gaps(res["trades"], p)
    (t,) = [t for t in res["trades"] if t["taken"]]
    assert t["gap"] == {
        "first_candle": "2023-12-27",
        "middle_candle": "2023-12-28",
        "last_candle": "2023-12-29",
        "top": 9.5,
        "bottom": 9.0,
    }
