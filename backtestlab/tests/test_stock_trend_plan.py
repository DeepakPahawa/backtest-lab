"""Stock Trend Plan: stock charges (STT both sides) and the per-sector signal summary."""

from __future__ import annotations

from datetime import date
from typing import Any

from backtestlab.services.etf_topn import Charges
from backtestlab.services.stock_trend_plan import StockCharges, by_sector


def _trade(
    sector: str, status: str, pnl_pct: float | None, exit_date: str | None, **kw: Any
) -> dict[str, Any]:
    taken = status != "MISSED"
    return {
        "asset_class": sector,
        "status": status,
        "taken": taken,
        "entry_date": "2024-01-02",
        "exit_date": exit_date,
        "pnl_pct": pnl_pct,
        "pnl": 100.0 if status == "WIN" else None,
        "days_held": 5 if exit_date else None,
        **kw,
    }


def test_by_sector_judges_signals_including_missed() -> None:
    trades = [
        _trade("IT", "WIN", 5.0, "2024-01-09"),
        _trade("IT", "MISSED", 5.0, "2024-01-10"),
        _trade("IT", "MISSED", -2.0, None),  # still open: not counted in the win rate
        _trade("IT", "MISSED", -4.0, "2024-01-12"),  # stopped out
        _trade("Power", "MISSED", 5.0, "2024-01-11"),
        _trade("Power", "PENDING", None, None),
    ]
    rows = {r["sector"]: r for r in by_sector(trades, {"IT": 3, "Power": 2, "Realty": 1})}
    assert rows["IT"]["signals"] == 4
    assert rows["IT"]["taken"] == 1
    assert rows["IT"]["missed"] == 3
    assert rows["IT"]["signal_win_rate_pct"] == 66.7  # 2 of the 3 that exited made money
    assert rows["IT"]["median_days_held"] == 5.0
    assert rows["IT"]["median_signal_pnl_pct"] == 1.5
    assert rows["IT"]["income"] == 100.0
    assert rows["Power"]["signals"] == 1  # PENDING is not a signal outcome yet
    assert rows["Realty"]["signals"] == 0
    assert rows["Realty"]["signal_win_rate_pct"] is None


def test_no_costs_means_no_stt() -> None:
    assert StockCharges(None)(100_000, buy=True, on=date(2024, 1, 2), equity_etf=True) == 0.0
    assert Charges(None)(100_000, buy=False, on=date(2024, 1, 2), equity_etf=True) == 0.0


def _two_stock_panel(score: Any) -> Any:
    import numpy as np
    import pandas as pd

    from backtestlab.services import etf_trend_plan as etf

    dates = pd.date_range("2024-01-01", periods=4, freq="B")
    flat = np.full((4, 2), 100.0)
    entry = np.zeros((4, 2), bool)
    entry[0] = True  # both signal on day 0, one slot
    return etf.Panel(
        dates=dates,
        symbols=["BIGCAP", "WINNER"],
        open=flat,
        high=flat,
        close=flat,
        turnover=np.array([[9e9, 1e6]] * 4),  # BIGCAP trades far more
        entry=entry,
        nifty_close=np.full(4, 100.0),
        classes={"BIGCAP": "IT", "WINNER": "IT"},
        kinds={},
        missing=[],
        equity_flags=[True, True],
        score=score,
    )


def _taken(panel: Any) -> list[str]:
    from backtestlab.services import etf_trend_plan as etf

    req = etf.TrendPlanRequest(position_pct=100, nifty_filter=False, costs=False)
    res = etf.simulate(panel, req, [0, 1], Charges(None), 0, 4)
    return [t["symbol"] for t in res["trades"] if t["taken"]]


def test_slot_goes_to_most_traded_without_a_score() -> None:
    assert _taken(_two_stock_panel(None)) == ["BIGCAP"]


def test_slot_goes_to_strongest_momentum_with_a_score() -> None:
    import numpy as np

    score = np.array([[5.0, 40.0]] * 4)  # WINNER has the stronger momentum
    assert _taken(_two_stock_panel(score)) == ["WINNER"]


def test_trim_missed_keeps_every_taken_trade_and_the_newest_missed() -> None:
    from backtestlab.services.stock_trend_plan import trim_missed

    trades = [
        _trade("IT", "MISSED", 1.0, None, id=1),
        _trade("IT", "WIN", 5.0, "2024-01-09", id=2),
        _trade("IT", "MISSED", 1.0, None, id=3),
        _trade("IT", "MISSED", 1.0, None, id=4),
        _trade("IT", "PENDING", None, None, id=5),
    ]
    assert [t["id"] for t in trim_missed(trades, 2)] == [2, 3, 4, 5]
    assert [t["id"] for t in trim_missed(trades, 0)] == [2, 5]
    assert len(trim_missed(trades, 99)) == 5


def test_gap_columns_name_the_three_candles_of_the_gap() -> None:
    import numpy as np
    import pandas as pd

    from backtestlab.services.fvg_gap import gap_columns as _gap_columns
    from backtestlab.services.trend_options import build_strategy

    n = 60
    idx = pd.date_range("2024-01-01", periods=n, freq="B", tz="Asia/Kolkata")
    close = np.full(n, 100.0)
    bars = pd.DataFrame(
        {"open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 1e6},
        index=idx,
    )
    # candles 40, 41, 42: candle 40 tops at 101, candle 42's low 105 leaves a gap 101..105
    bars.iloc[41, bars.columns.get_loc("close")] = 106.0
    bars.iloc[41, bars.columns.get_loc("high")] = 107.0
    bars.iloc[42, bars.columns.get_loc("low")] = 105.0
    bars.iloc[42, bars.columns.get_loc("close")] = 106.0
    bars.iloc[42, bars.columns.get_loc("high")] = 107.0
    for col, v in (("open", 106.0), ("close", 106.0), ("high", 107.0), ("low", 105.5)):
        bars.iloc[43:, bars.columns.get_loc(col)] = v  # price stays above the gap: still live
    strategy = build_strategy(
        "stock_fvg_confirm",
        {"min_size_atr": 0, "displacement_atr": 0, "min_body_pct": 0, "bos_lookback": 0},
    )
    naive = pd.DatetimeIndex(idx.tz_localize(None).normalize())
    cols = _gap_columns(strategy, bars, naive)
    k = 45  # a later bar, gap still live
    day = lambda key: str(np.datetime64(int(cols[key][k]), "D"))  # noqa: E731
    assert day("gap_c1") == str(naive[40].date())
    assert day("gap_c2") == str(naive[41].date())
    assert day("gap_c3") == str(naive[42].date())
    assert (cols["gap_bottom"][k], cols["gap_top"][k]) == (101.0, 105.0)
    assert np.isnan(cols["gap_c1"][30])  # before the gap formed
