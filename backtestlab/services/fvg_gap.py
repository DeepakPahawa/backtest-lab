"""The Fair Value Gap behind a trade, for FVG strategies (display only).

Rules: nothing here feeds a buy or sell decision. The gap of a signal is read at the signal day's
bar, from the strategy's own ``FVG(...)`` call, so it uses only bars up to that closed bar (no
lookahead). Shared by the ETF and stock trend plans.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.expr import Evaluator, parse

D1 = Timeframe.D1

GAP_KEYS = ("c1", "c2", "c3", "top", "bottom")


def fvg_call(strategy: Any) -> str:
    """The first ``FVG(...)`` call in the buy rule (balanced parentheses), or ""."""
    text: str = strategy.texts.get("entry_long", "")
    start = text.find("FVG(")
    if start < 0:
        return ""
    depth = 0
    for i in range(start + 3, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return text[start : i + 1]
    return ""


def gap_columns(strategy: Any, bars: pd.DataFrame, idx: pd.DatetimeIndex) -> dict[str, Any]:
    """For FVG strategies: per bar, the dates (epoch days) of the active bullish gap's three
    candles and its price bounds. Display only (the buy rule itself is untouched)."""
    call = fvg_call(strategy)
    if not call:
        return {}
    ev = Evaluator(FrameSet(D1, {D1: bars}), strategy.params.model_dump())
    series = {
        k: np.asarray(ev.eval(parse(f"{call}.{k}"), D1), dtype=float)
        for k in ("bull_born", "bull_top", "bull_bottom")
    }
    born = series["bull_born"]
    days = idx.to_numpy("datetime64[D]").astype("int64").astype(float)
    out: dict[str, Any] = {"gap_top": series["bull_top"], "gap_bottom": series["bull_bottom"]}
    ok = ~np.isnan(born)
    pos = np.where(ok, born, 0).astype(int)
    for name, back in (("c1", 2), ("c2", 1), ("c3", 0)):
        out[f"gap_{name}"] = np.where(
            ok & (pos - back >= 0), days[np.maximum(pos - back, 0)], np.nan
        )
    return out


def epoch_day(value: float) -> str:
    return str(np.datetime64(int(value), "D"))


def attach_gaps(trades: list[dict[str, Any]], panel: Any) -> None:
    """Give each trade the Fair Value Gap it retests (``gap``: the dates of its three candles and
    its price range), read at the signal day. None when the strategy has no gap."""
    gap = panel.gap
    if gap is None:
        return
    col = {s: i for i, s in enumerate(panel.symbols)}
    for t in trades:
        k = int(panel.dates.searchsorted(pd.Timestamp(t["signal_date"])))
        j = col.get(t["symbol"])
        if j is None or k >= len(panel.dates) or np.isnan(gap["c1"][k, j]):
            t["gap"] = None
            continue
        t["gap"] = {
            "first_candle": epoch_day(gap["c1"][k, j]),
            "middle_candle": epoch_day(gap["c2"][k, j]),
            "last_candle": epoch_day(gap["c3"][k, j]),
            "top": round(float(gap["top"][k, j]), 2),
            "bottom": round(float(gap["bottom"][k, j]), 2),
        }
