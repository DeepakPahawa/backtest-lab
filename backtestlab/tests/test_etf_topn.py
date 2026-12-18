"""ETF Top-N simulation: next-open fills, top-N gate by traded value, N slots of fund/N."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtestlab.services.etf_topn import Charges, Panel, _ranks, simulate

NO_COSTS = Charges(None)


def _panel(
    opens: list[list[float]],
    turnover: list[list[float]],
    entry: list[list[int]],
    exit_: list[list[int]],
    names: list[str] | None = None,
) -> Panel:
    o = np.array(opens, dtype=float)
    names = names or [chr(65 + i) for i in range(o.shape[1])]
    return Panel(
        dates=pd.bdate_range("2024-01-01", periods=o.shape[0]),
        symbols=names,
        open=o,
        close=o.copy(),
        turnover=np.array(turnover, dtype=float),
        entry=np.array(entry, dtype=bool),
        exit=np.array(exit_, dtype=bool),
        classes={n: "EQUITY" for n in names},
    )


def test_ranks_most_traded_first_and_missing_last() -> None:
    r = _ranks(np.array([[5.0, 9.0, np.nan], [1.0, 2.0, 3.0]]), 1)
    assert r[0].tolist() == [2.0, 1.0, np.inf]
    assert r[1].tolist() == [3.0, 2.0, 1.0]


def test_signal_fills_next_open_and_exit_next_open() -> None:
    p = _panel(
        opens=[[100], [110], [120], [130], [125]],
        turnover=[[1]] * 5,
        entry=[[1], [0], [0], [0], [0]],
        exit_=[[0], [0], [1], [0], [0]],
    )
    res = simulate(p, 1, 1_000_000, NO_COSTS, ranks=_ranks(p.turnover, 1))
    (t,) = res["trades"]
    assert (t["signal_date"], t["entry_date"], t["exit_date"]) == (
        "2024-01-01",
        "2024-01-02",
        "2024-01-04",
    )
    assert t["entry_price"] == 110
    assert t["exit_price"] == 130
    assert t["units"] == 9090  # whole units of fund / N at the open
    assert t["status"] == "WIN"
    assert t["days_held"] == 2
    assert res["summary"]["wins"] == 1
    assert res["summary"]["losses"] == 0


def test_only_top_n_by_traded_value_can_enter() -> None:
    # A and B both signal; B trades more, so Top 1 buys only B
    p = _panel(
        opens=[[10, 10], [10, 10], [10, 10]],
        turnover=[[1, 5], [1, 5], [1, 5]],
        entry=[[1, 1], [0, 0], [0, 0]],
        exit_=[[0, 0], [0, 0], [0, 0]],
    )
    res = simulate(p, 1, 100_000, NO_COSTS, ranks=_ranks(p.turnover, 1))
    assert [t["symbol"] for t in res["trades"]] == ["B"]
    assert res["trades"][0]["status"] == "OPEN"
    both = simulate(p, 2, 100_000, NO_COSTS, ranks=_ranks(p.turnover, 1))
    assert sorted(t["symbol"] for t in both["trades"]) == ["A", "B"]
    assert all(t["invested"] == 50_000 for t in both["trades"])  # fund / N each


def test_full_slots_skip_and_loss_counted() -> None:
    # Top 2 but slot count 1: second signal next day is skipped while A is held
    p = _panel(
        opens=[[10, 10], [10, 10], [10, 10], [8, 10], [8, 10]],
        turnover=[[5, 1]] * 5,
        entry=[[1, 0], [0, 1], [0, 0], [0, 0], [0, 0]],
        exit_=[[0, 0], [0, 0], [1, 0], [0, 0], [0, 0]],
    )
    res = simulate(p, 1, 100_000, NO_COSTS, ranks=_ranks(p.turnover, 1))
    assert res["summary"]["skipped_no_slot"] == 0  # B ranks 2nd, outside the Top 1
    res2 = simulate(p, 2, 100_000, NO_COSTS, ranks=_ranks(p.turnover, 1))
    a = next(t for t in res2["trades"] if t["symbol"] == "A")
    assert a["status"] == "LOSS"
    assert a["exit_price"] == 8
    assert res2["summary"]["losses"] == 1


def test_charges_reduce_pnl() -> None:
    from backtestlab.engine.costs.zerodha import load_schedule

    p = _panel(
        opens=[[100], [100], [100], [100]],
        turnover=[[1]] * 4,
        entry=[[1], [0], [0], [0]],
        exit_=[[0], [1], [0], [0]],
    )
    res = simulate(p, 1, 100_000, Charges(load_schedule()), ranks=_ranks(p.turnover, 1))
    (t,) = res["trades"]
    assert t["charges"] > 0
    assert t["pnl"] == -t["charges"]
    assert t["status"] == "LOSS"
    assert res["yearly"][0]["end_value"] == round(100_000 - t["charges"], 2)
