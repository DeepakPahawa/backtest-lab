"""Pool simulation: all free cash split across a day's signals, sell at the target level."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backtestlab.services.pool_sim import _Series, _simulate


def _series(name: str, close: list[float], high: list[float], signal: list[int]) -> _Series:
    idx = pd.bdate_range("2024-01-01", periods=len(close), tz="Asia/Kolkata")
    bars = pd.DataFrame({"high": high, "close": close}, index=idx)
    return _Series(name, bars, np.array(signal, dtype=bool))


def test_all_cash_split_and_target_exit() -> None:
    a = _series("A", [100, 100, 101, 103], [100, 100, 102.5, 103], [1, 0, 0, 0])
    b = _series("B", [50, 50, 50, 50], [50, 50, 50, 50], [1, 0, 0, 0])
    res = _simulate([a, b], 2.0, 1_000_000, "split_all", True)
    s = res["summary"]
    assert (s["signals"], s["trades"], s["skipped"], s["open"]) == (2, 2, 0, 1)
    ledger = {r["symbol"]: r for r in res["ledger"]}
    assert ledger["A"]["invested"] == ledger["B"]["invested"] == 500_000  # cash split equally
    assert ledger["A"]["status"] == "TARGET"
    assert ledger["A"]["days_held"] == 2
    assert ledger["A"]["sell_value"] == 510_000  # sold at exactly +2%, not the day's close
    assert ledger["B"]["status"] == "OPEN"
    assert s["final_pool"] == 1_010_000  # open trade carried at cost


def test_signal_with_no_free_cash_is_skipped_and_cap_leaves_cash() -> None:
    a = _series("A", [100] * 5, [100] * 5, [1, 1, 0, 0, 0])
    all_in = _simulate([a], 2.0, 1_000_000, "split_all", True)["summary"]
    half = _simulate([a], 2.0, 1_000_000, "split_half", True)["summary"]
    assert (all_in["trades"], all_in["skipped"]) == (1, 1)  # first buy used all the cash
    assert (half["trades"], half["skipped"]) == (2, 0)
