"""Explain a trade through Smart Money Concepts: which of the SMC ingredients were present.

Rules of the thing:

* The explanation is **as of the last bar that had closed by the entry** (``when``): a trade
  filled at the open of bar ``t`` is explained from bar ``t-1``, and a mid-bar ``when`` never
  uses the bar still in progress. Nothing after that is used, so
  it describes what a trader could have seen, not hindsight.
* Five checks per side, each pass/fail with a plain-language detail: structure (trend and the
  last BOS/CHoCH), liquidity sweep, order block, fair value gap, premium/discount.
* ``score`` is checks passed out of five; the verdict only labels it, it is not a signal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

from backtestlab.indicators.fvg import FairValueGap, FvgParams
from backtestlab.indicators.smc import SmartMoney, SmcParams

Side = Literal["long", "short"]


@dataclass(frozen=True, slots=True)
class SmcCheck:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True, slots=True)
class SmcExplanation:
    side: Side
    signal_bar: pd.Timestamp
    close: float
    checks: list[SmcCheck] = field(default_factory=list)

    @property
    def score(self) -> int:
        return sum(c.passed for c in self.checks)

    @property
    def verdict(self) -> str:
        if self.score >= 4:
            return "textbook SMC setup"
        if self.score >= 2:
            return "partial SMC setup"
        return "not an SMC trade"


def _ago(index: pd.DatetimeIndex, now: int, at: int) -> str:
    n = now - at
    return f"{n} bar{'s' if n != 1 else ''} ago ({index[at]:%Y-%m-%d %H:%M})"


def _closed_ends(bars: pd.DataFrame, index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """When each bar closes: its ``bar_end`` column, else its label plus the usual bar length."""
    if "bar_end" in bars:
        return pd.DatetimeIndex(bars["bar_end"])
    step = pd.Series(index).diff().median()
    return index + step


def explain_trade(
    bars: pd.DataFrame,
    when: pd.Timestamp,
    side: Side = "long",
    params: SmcParams | None = None,
    sweep_lookback: int = 30,
) -> SmcExplanation:
    """SMC checklist for a ``side`` trade entered at ``when`` (the fill time, e.g. next open)."""
    index = pd.DatetimeIndex(bars.index)
    now = int(_closed_ends(bars, index).searchsorted(when, side="right")) - 1  # last closed bar
    if now < 0:
        raise ValueError(f"No bars before {when}")
    smc = SmartMoney(params or SmcParams()).compute(bars.iloc[: now + 1])
    fvg = FairValueGap(FvgParams()).compute(bars.iloc[: now + 1])
    row, sign = smc.iloc[now], 1.0 if side == "long" else -1.0
    if np.isnan(row["trend"]):
        raise ValueError("Not enough bars before the entry to evaluate SMC (warm-up)")
    close = float(bars["close"].iloc[now])
    want = "bullish" if sign > 0 else "bearish"

    checks = [
        _structure(smc, index, now, sign, want),
        _sweep(smc, index, now, sign, sweep_lookback),
        _order_block(smc, index, now, sign, want),
        _gap(fvg, close, sign, want),
        _zone(row, sign, close),
    ]
    return SmcExplanation(side, index[now], close, checks)


def _structure(
    smc: pd.DataFrame, index: pd.DatetimeIndex, now: int, sign: float, want: str
) -> SmcCheck:
    trend = float(smc["trend"].iloc[now])
    events = (smc["bos"].fillna(0) + smc["choch"].fillna(0)).to_numpy()
    last = np.flatnonzero(events != 0)
    if not last.size:
        return SmcCheck("Market structure", False, "no structure break yet")
    at = int(last[-1])
    kind = "CHoCH" if smc["choch"].iloc[at] != 0 else "BOS"
    ok = trend == sign
    word = "up" if events[at] > 0 else "down"
    level = smc["break_level"].iloc[at]
    detail = f"last break was a {kind} {word} through {level:.2f}, {_ago(index, now, at)}"
    return SmcCheck(
        "Market structure",
        ok,
        f"{detail}; trend is {want}" if ok else f"{detail}; against a {want} trade",
    )


def _sweep(
    smc: pd.DataFrame, index: pd.DatetimeIndex, now: int, sign: float, lookback: int
) -> SmcCheck:
    sw = smc["sweep"].fillna(0).to_numpy()
    window = np.flatnonzero(sw[max(0, now - lookback + 1) : now + 1] == sign)
    side_word = "sell-side (below lows)" if sign > 0 else "buy-side (above highs)"
    if not window.size:
        return SmcCheck(
            "Liquidity sweep", False, f"no {side_word} sweep in the last {lookback} bars"
        )
    at = max(0, now - lookback + 1) + int(window[-1])
    return SmcCheck(
        "Liquidity sweep",
        True,
        f"{side_word} liquidity taken at {smc['sweep_level'].iloc[at]:.2f}, {_ago(index, now, at)}",
    )


def _order_block(
    smc: pd.DataFrame, index: pd.DatetimeIndex, now: int, sign: float, want: str
) -> SmcCheck:
    pre = "ob_bull" if sign > 0 else "ob_bear"
    top, bot = smc[f"{pre}_top"].iloc[now], smc[f"{pre}_bottom"].iloc[now]
    if np.isnan(top):
        return SmcCheck("Order block", False, f"no active {want} order block")
    retest = smc["ob_signal"].iloc[now] == sign
    formed = np.flatnonzero(smc["ob"].to_numpy() == sign)
    since = f", formed {_ago(index, now, int(formed[-1]))}" if formed.size else ""
    where = "first retest on this bar" if retest else "price has not retested it on this bar"
    return SmcCheck("Order block", bool(retest), f"{want} OB {bot:.2f}-{top:.2f}{since}; {where}")


def _gap(fvg: pd.DataFrame, close: float, sign: float, want: str) -> SmcCheck:
    pre = "bull" if sign > 0 else "bear"
    top, bot = fvg[f"{pre}_top"].iloc[-1], fvg[f"{pre}_bottom"].iloc[-1]
    if np.isnan(top):
        return SmcCheck("Fair value gap", False, f"no unfilled {want} gap")
    return SmcCheck(
        "Fair value gap", True, f"unfilled {want} gap {bot:.2f}-{top:.2f}, close {close:.2f}"
    )


def _zone(row: pd.Series, sign: float, close: float) -> SmcCheck:
    pos = row["range_pos"]
    if np.isnan(pos):
        return SmcCheck("Premium / discount", False, "no swing range yet")
    zone = "discount" if pos < 0.5 else "premium"
    ok = (pos < 0.5) == (sign > 0)
    lo, hi = row["range_low"], row["range_high"]
    detail = f"close {close:.2f} is in {zone} ({pos:.0%} of range {lo:.2f}-{hi:.2f})"
    return SmcCheck("Premium / discount", ok, detail)
