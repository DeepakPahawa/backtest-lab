"""Run metrics: success rate with a Wilson interval, trade statistics, equity statistics and
benchmark comparison. Pure functions over pandas objects, shared by the store, the CLI, the
leaderboard and the tearsheet.

Definitions (also in ``docs/results.md``):

* **success rate** = successes / (successes + failures) x 100. Breakevens are reported
  separately and left out. ``None`` with no decided trades.
* **wins / losses** count trades by the sign of net P&L (after costs); they match successes /
  failures under the default ``net_pnl`` classifier but not under ``r_multiple`` etc.
* **payoff ratio** = avg win / |avg loss|; **profit factor** = gross wins / |gross losses|;
  **expectancy** = mean net P&L per trade (rupees) and mean R over trades that had a stop.
* **CAGR, Sharpe, Sortino, Calmar** come from the equity curve sampled at each day's last
  bar (risk-free rate 0, annualised by the curve's own spacing: 252 / 52 / 12 per year).
* **exposure %** = time with a position open / (time span x symbols), from trade intervals.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd

IST = "Asia/Kolkata"

MIN_TRADES = 30
"""Fewer decided trades than this and a success rate is flagged ``low confidence``."""

Z95 = 1.959963984540054

GROUPABLE = (
    "strategy",
    "strategy_version",
    "run_id",
    "symbol",
    "instrument",
    "industry",
    "sector",
    "segment",
    "timeframe",
    "year",
    "side",
    "exit_reason",
    "pattern",
    "outcome_classifier",
)
"""Columns trades can be grouped by in metrics, leaderboards and exports."""


def wilson_interval(successes: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval for a binomial proportion, in percent. ``None`` when ``n == 0``."""
    if n <= 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return 100.0 * max(0.0, centre - half), 100.0 * min(1.0, centre + half)


def confidence_label(decided: int, min_trades: int = MIN_TRADES) -> str:
    if decided == 0:
        return "no trades"
    return "low confidence" if decided < min_trades else "ok"


def _streaks(signs: Sequence[int]) -> tuple[int, int]:
    best_w = best_l = cur_w = cur_l = 0
    for s in signs:
        if s > 0:
            cur_w, cur_l = cur_w + 1, 0
        elif s < 0:
            cur_w, cur_l = 0, cur_l + 1
        else:
            cur_w = cur_l = 0
        best_w, best_l = max(best_w, cur_w), max(best_l, cur_l)
    return best_w, best_l


def _f(x: Any) -> float | None:
    if x is None:
        return None
    v = float(x)
    return None if math.isnan(v) or math.isinf(v) else v


def trade_stats(trades: pd.DataFrame, min_trades: int = MIN_TRADES) -> dict[str, Any]:
    """Statistics of a set of trades (rows of the ``trades`` table, in any order).

    Needs columns ``outcome``, ``net_pnl``, ``gross_pnl``, ``costs``, ``return_pct``,
    ``r_multiple``, ``bars_held``, ``exit_time``; optional ``entry_time`` / ``symbol`` for
    exposure (see :func:`exposure_pct`).
    """
    n = len(trades)
    out: dict[str, Any] = {"trades": n}
    if n == 0:
        out.update(
            successes=0,
            failures=0,
            breakevens=0,
            success_rate=None,
            success_rate_low=None,
            success_rate_high=None,
            confidence=confidence_label(0, min_trades),
        )
        return out
    t = trades.sort_values("exit_time", kind="stable")
    outcome = t["outcome"].astype(str)
    succ = int((outcome == "SUCCESS").sum())
    fail = int((outcome == "FAILURE").sum())
    be = int((outcome == "BREAKEVEN").sum())
    decided = succ + fail
    ci = wilson_interval(succ, decided)
    pnl = t["net_pnl"].astype(float)
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]
    avg_win = _f(wins.mean()) if len(wins) else None
    avg_loss = _f(losses.mean()) if len(losses) else None
    r = pd.to_numeric(t["r_multiple"], errors="coerce").dropna()
    win_streak, loss_streak = _streaks(np.sign(pnl.to_numpy()).astype(int).tolist())
    out.update(
        successes=succ,
        failures=fail,
        breakevens=be,
        success_rate=100.0 * succ / decided if decided else None,
        success_rate_low=ci[0] if ci else None,
        success_rate_high=ci[1] if ci else None,
        confidence=confidence_label(decided, min_trades),
        wins=len(wins),
        losses=len(losses),
        win_rate=100.0 * len(wins) / n,
        avg_win=avg_win,
        avg_loss=avg_loss,
        payoff_ratio=(avg_win / -avg_loss) if avg_win is not None and avg_loss else None,
        profit_factor=_f(wins.sum() / -losses.sum()) if len(losses) else None,
        expectancy=_f(pnl.mean()),
        expectancy_r=_f(r.mean()) if len(r) else None,
        trades_with_r=len(r),
        avg_return_pct=_f(t["return_pct"].astype(float).mean()),
        gross_pnl=_f(t["gross_pnl"].astype(float).sum()),
        costs=_f(t["costs"].astype(float).sum()),
        net_pnl=_f(pnl.sum()),
        avg_bars_held=_f(t["bars_held"].astype(float).mean()),
        longest_win_streak=win_streak,
        longest_loss_streak=loss_streak,
        best_trade=_f(pnl.max()),
        worst_trade=_f(pnl.min()),
    )
    if {"entry_time", "exit_time"} <= set(t.columns):
        out["exposure_pct"] = exposure_pct(t)
    return out


def exposure_pct(trades: pd.DataFrame, span: tuple[Any, Any] | None = None) -> float | None:
    """Share of time with a position open, averaged over the symbols traded, in percent.

    ``span`` defaults to first entry .. last exit. Overlapping trades of one symbol count once.
    """
    if trades.empty:
        return None
    entry = pd.to_datetime(trades["entry_time"], utc=True)
    exit_ = pd.to_datetime(trades["exit_time"], utc=True)
    lo, hi = (entry.min(), exit_.max()) if span is None else map(pd.Timestamp, span)
    total = (hi - lo).total_seconds()
    if total <= 0:
        return None
    sym = trades["symbol"] if "symbol" in trades.columns else pd.Series("_", index=trades.index)
    covered = 0.0
    for _, idx in sym.groupby(sym).groups.items():
        spans = sorted(zip(entry.loc[idx], exit_.loc[idx], strict=True))
        cur_s, cur_e = spans[0]
        for s, e in spans[1:]:
            if s <= cur_e:
                cur_e = max(cur_e, e)
            else:
                covered += (cur_e - cur_s).total_seconds()
                cur_s, cur_e = s, e
        covered += (cur_e - cur_s).total_seconds()
    return min(100.0, 100.0 * covered / (total * sym.nunique()))


def periods_per_year(index: pd.DatetimeIndex) -> int:
    if len(index) < 3:
        return 252
    gap = float(pd.Series(index).diff().dropna().dt.total_seconds().median()) / 86_400
    return 252 if gap <= 4 else 52 if gap <= 10 else 12


def daily_equity(equity: pd.Series) -> pd.Series:
    """The curve at each calendar day's last bar (IST days)."""
    if equity.empty:
        return equity
    idx = pd.DatetimeIndex(equity.index)
    idx = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    s = pd.Series(equity.to_numpy(dtype=float), index=idx)
    return s.groupby(idx.normalize()).last()


def drawdown(equity: pd.Series) -> pd.Series:
    """Fraction below the running peak (<= 0)."""
    peak = equity.cummax()
    return (equity - peak) / peak


def equity_stats(equity: pd.Series, initial_capital: float) -> dict[str, Any]:
    """Total return, CAGR, max drawdown, Sharpe, Sortino and Calmar of an equity curve."""
    out: dict[str, Any] = {
        "initial_capital": initial_capital,
        "final_equity": None,
        "total_return_pct": None,
        "cagr_pct": None,
        "max_drawdown_pct": None,
        "sharpe": None,
        "sortino": None,
        "calmar": None,
    }
    if equity.empty or initial_capital <= 0:
        return out
    final = float(equity.iloc[-1])
    out["final_equity"] = final
    out["total_return_pct"] = 100.0 * (final / initial_capital - 1)
    max_dd = float(drawdown(equity).min())
    out["max_drawdown_pct"] = 100.0 * max_dd
    daily = daily_equity(equity)
    idx = pd.DatetimeIndex(daily.index)
    years = (idx[-1] - idx[0]).days / 365.25 if len(idx) > 1 else 0.0
    if years > 0 and final > 0:
        out["cagr_pct"] = 100.0 * ((final / initial_capital) ** (1 / years) - 1)
    rets = pd.concat([pd.Series([initial_capital]), daily.reset_index(drop=True)]).pct_change()
    rets = rets.dropna()
    ppy = periods_per_year(idx)
    if len(rets) > 1:
        sd = float(rets.std(ddof=1))
        mean = float(rets.mean())
        if sd > 0:
            out["sharpe"] = mean / sd * math.sqrt(ppy)
        downside = rets[rets < 0]
        dsd = float(np.sqrt((downside**2).sum() / len(rets))) if len(downside) else 0.0
        if dsd > 0:
            out["sortino"] = mean / dsd * math.sqrt(ppy)
    if out["cagr_pct"] is not None and max_dd < 0:
        out["calmar"] = out["cagr_pct"] / (-100.0 * max_dd)
    return out


def period_return_pct(closes: pd.Series, start: Any = None, end: Any = None) -> float | None:
    """Buy-and-hold return between the first close on/after ``start`` and the last on/before
    ``end``, in percent."""
    s = closes.dropna()
    if start is not None:
        s = s[pd.DatetimeIndex(s.index).date >= pd.Timestamp(start).date()]
    if end is not None:
        s = s[pd.DatetimeIndex(s.index).date <= pd.Timestamp(end).date()]
    if len(s) < 2 or float(s.iloc[0]) <= 0:
        return None
    return 100.0 * (float(s.iloc[-1]) / float(s.iloc[0]) - 1)


def with_year(trades: pd.DataFrame) -> pd.DataFrame:
    if "year" in trades.columns or trades.empty:
        return trades
    out = trades.copy()
    out["year"] = pd.to_datetime(out["exit_time"], utc=True).dt.tz_convert(IST).dt.year
    return out


def grouped_stats(
    trades: pd.DataFrame, by: Sequence[str], min_trades: int = MIN_TRADES
) -> pd.DataFrame:
    """:func:`trade_stats` for every group of ``by`` columns, one row per group."""
    bad = [b for b in by if b not in GROUPABLE]
    if bad:
        raise ValueError(f"Cannot group by {', '.join(bad)}; choose from {', '.join(GROUPABLE)}")
    df = with_year(trades)
    if df.empty:
        return pd.DataFrame(columns=[*by, "trades"])
    keys = list(by)
    filled = df.assign(**{k: df[k].fillna("(none)") for k in keys})
    rows = []
    for key, grp in filled.groupby(keys, sort=True, dropna=False):
        vals = key if isinstance(key, tuple) else (key,)
        rows.append({**dict(zip(keys, vals, strict=True)), **trade_stats(grp, min_trades)})
    return pd.DataFrame(rows)
