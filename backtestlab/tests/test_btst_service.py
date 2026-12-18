"""BTST replay: pool split, compounding, caps, slippage, tax with losses carried, filters."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backtestlab.services.btst import (
    BtstRequest,
    Frictions,
    _by_year,
    _filter,
    daily_exit,
    intraday_exit,
    reality_check,
    simulate,
)


def _trades(rows: list[tuple[str, str, float]], turnover: float = 1e12) -> pd.DataFrame:
    """(symbol, entry date, net return %); exits the next calendar day."""
    df = pd.DataFrame(rows, columns=["symbol", "date", "net_ret"])
    df["date"] = pd.to_datetime(df["date"])
    df["exit_date"] = df["date"] + pd.Timedelta(days=1)
    df["gap"] = df["net_ret"]
    df["turnover"] = turnover
    df["sector"] = ["Tech" if s.startswith("T") else "Bank" for s in df["symbol"]]
    df["industry"] = df["sector"]
    return df


def test_pool_split_equally_and_compounds() -> None:
    t = _trades([("A", "2024-01-01", 10.0), ("B", "2024-01-01", -2.0), ("A", "2024-01-02", 5.0)])
    sim = simulate(t, 1_000_000).trades
    assert list(sim["invested"]) == [500_000, 500_000, 1_040_000]
    assert list(sim["profit"]) == pytest.approx([50_000, -10_000, 52_000])
    flat = simulate(t, 1_000_000, Frictions(compounding=False)).trades
    assert flat["invested"].iloc[2] == 1_000_000  # profits not reinvested


def test_per_stock_and_traded_value_caps_leave_cash() -> None:
    t = _trades([("A", "2024-01-01", 10.0)], turnover=10_000_000)
    assert simulate(t, 1_000_000, Frictions(max_per_stock_pct=25)).trades["invested"][0] == 250_000
    sim = simulate(t, 1_000_000, Frictions(max_pct_of_turnover=1)).trades
    assert sim["invested"][0] == 100_000  # 1% of a 1 crore traded value
    assert bool(sim["capped"][0])


def test_slippage_is_paid_on_both_sides() -> None:
    t = _trades([("A", "2024-01-01", 0.5)])
    sim = simulate(t, 1_000_000, Frictions(slippage_pct=0.1)).trades
    assert sim["ret"][0] == pytest.approx(0.3)
    assert sim["profit"][0] == pytest.approx(3_000)


def test_tax_on_yearly_profit_after_losses_carried_forward() -> None:
    t = _trades([("A", "2023-06-01", -10.0), ("A", "2024-06-03", 20.0), ("A", "2025-06-02", 10.0)])
    sim = simulate(t, 100.0, Frictions(tax_pct=20))
    # 2023: -10 -> pool 90, loss 10 carried. 2024: +18, taxable 8 -> tax 1.6, pool 106.4.
    # 2025: +10.64, tax 2.128 -> pool 114.912
    assert sim.taxes.to_dict() == pytest.approx({2023: 0.0, 2024: 1.6, 2025: 2.128})
    years = _by_year(sim, 100.0)
    assert years[-1]["end"] == pytest.approx(114.912)


def test_by_year_carries_the_pool_forward() -> None:
    sim = simulate(_trades([("A", "2024-12-30", 10.0), ("A", "2025-01-02", 10.0)]), 100.0)
    y24, y25 = _by_year(sim, 100.0)
    assert (y24["year"], y24["start"], y24["end"]) == (2024, 100.0, pytest.approx(110.0))
    assert (y25["start"], y25["end"]) == (pytest.approx(110.0), pytest.approx(121.0))


def test_reality_check_starts_ideal_and_ends_at_the_settings() -> None:
    t = _trades([("A", "2024-01-01", 1.0), ("B", "2024-01-02", 1.0)])
    f = Frictions(compounding=False, max_per_stock_pct=50, slippage_pct=0.2, tax_pct=20)
    steps = reality_check(t, 100.0, f)
    assert steps[0]["final"] == pytest.approx(100 * 1.01 * 1.01)
    assert steps[-1]["step"].startswith("No compounding")
    assert len(steps) == 5  # ideal, cap, slippage, tax, no compounding (no turnover cap set)


def test_filters_drop_weak_stocks_sectors_and_symbols() -> None:
    rows = [("A", f"2024-01-{d:02d}", -1.0) for d in range(1, 6)]  # 0% success, 5 trades
    rows += [("B", f"2024-01-{d:02d}", 1.0) for d in range(1, 6)]
    rows += [("C", "2024-01-01", -1.0), ("TCS", "2024-01-01", 1.0)]  # C: 1 trade, not judged
    t = _trades(rows)
    kept, dropped = _filter(BtstRequest(min_success_pct=50, min_trades=3), t)
    assert dropped == ["A"]
    assert set(kept["symbol"]) == {"B", "C", "TCS"}
    _, dropped = _filter(BtstRequest(exclude_sectors=["Tech"], exclude_symbols=["b"]), t)
    assert dropped == ["B", "TCS"]


def _bars(*rows: tuple[float, float, float, float], n: int = 75) -> np.ndarray:
    """One trade's 5-minute OHLC bars from 09:15 (NaN after the given ones)."""
    arr = np.full((4, 1, n), np.nan)
    for j, bar in enumerate(rows):
        arr[:, 0, j] = bar
    return arr


def _exit(
    bars: np.ndarray, n_bars: int = 9, tg: float | None = 1.0, sp: float | None = 1.0
) -> tuple[float, str]:
    price, reason = intraday_exit(np.array([100.0]), bars, n_bars, tg, sp)
    return float(price[0]), str(reason[0])


def test_intraday_exit_target_stop_gap_and_time() -> None:
    assert _exit(_bars((100.2, 101.5, 100.0, 101.2))) == (101.0, "TARGET")
    assert _exit(_bars((100.0, 100.3, 98.8, 99.0))) == (99.0, "STOP")
    assert _exit(_bars((102.5, 103.0, 102.0, 102.8))) == (102.5, "TARGET")  # gap above target
    assert _exit(_bars((97.0, 98.0, 96.5, 97.5))) == (97.0, "STOP")  # gap below the stop
    assert _exit(_bars((100.0, 101.2, 98.9, 100.0))) == (99.0, "STOP")  # both in one bar
    # neither level by the 10:00 bar (9 bars), the last close then is the price
    calm = _bars(*[(100.0, 100.5, 99.5, 100.1 + j / 100) for j in range(12)])
    price, reason = _exit(calm)
    assert (price, reason) == (pytest.approx(100.18), "TIME")  # type: ignore[comparison-overlap]
    assert _exit(calm, tg=None, sp=None)[1] == "TIME"
    assert _exit(_bars())[1] == "NO_DATA"


def test_intraday_exit_skips_missing_bars() -> None:
    bars = _bars((100.0, 100.2, 99.9, 100.1))
    bars[:, 0, 3] = (100.1, 101.4, 100.0, 101.2)  # bars 1-2 missing, target on bar 3
    assert _exit(bars) == (101.0, "TARGET")


def _day(
    o: float, h: float, lo: float, c: float, tg: float | None = 2.0, sp: float | None = None
) -> tuple[float, str]:
    price, reason = daily_exit(np.array([100.0]), np.array([[o], [h], [lo], [c]]), tg, sp)
    return float(price[0]), str(reason[0])


def test_daily_exit_target_else_close() -> None:
    assert _day(100.5, 102.5, 99.0, 100.0) == (102.0, "TARGET")
    assert _day(103.0, 104.0, 101.0, 101.5) == (103.0, "TARGET")  # opened above the target
    assert _day(100.5, 101.5, 97.0, 98.0) == (98.0, "CLOSE")  # no stop: held to the close
    assert _day(100.5, 101.5, 97.0, 98.0, sp=2.0) == (98.0, "STOP")
    assert _day(96.0, 101.0, 95.0, 99.0, sp=2.0) == (96.0, "STOP")  # opened below the stop
    assert _day(100.0, 102.5, 97.5, 101.0, sp=2.0) == (98.0, "BOTH")  # both: counted as stop
    assert _day(100.0, 101.0, 99.0, 100.7, tg=None) == (100.7, "CLOSE")
    assert _day(np.nan, np.nan, np.nan, np.nan)[1] == "NO_DATA"
