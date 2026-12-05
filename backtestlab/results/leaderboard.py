"""Leaderboards: success rate and expectancy by strategy x any grouping (industry, timeframe,
sector, year, pattern, ...), as a ranked table or a strategy x group matrix.

    trades = store.trades(latest_only=True, industry="Pharmaceuticals", timeframe="4H")
    leaderboard(trades, ["industry", "timeframe"])   # which strategy works best there?
"""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from backtestlab.results.metrics import MIN_TRADES, grouped_stats

COLUMNS = (
    "trades",
    "successes",
    "failures",
    "breakevens",
    "success_rate",
    "success_rate_low",
    "success_rate_high",
    "expectancy",
    "expectancy_r",
    "profit_factor",
    "payoff_ratio",
    "avg_return_pct",
    "net_pnl",
    "avg_bars_held",
    "confidence",
)

SORTABLE = (
    "success_rate",
    "success_rate_low",
    "expectancy",
    "expectancy_r",
    "profit_factor",
    "payoff_ratio",
    "avg_return_pct",
    "net_pnl",
    "trades",
)


def leaderboard(
    trades: pd.DataFrame,
    group_by: Sequence[str] = (),
    *,
    sort_by: str = "success_rate",
    min_trades: int = 0,
    confidence_trades: int = MIN_TRADES,
    top: int | None = None,
) -> pd.DataFrame:
    """One row per (strategy, *group_by), ranked by ``sort_by`` (best first, ties by trades).

    Groups with fewer than ``min_trades`` trades are dropped; fewer than
    ``confidence_trades`` decided trades are labelled ``low confidence``.
    """
    if sort_by not in SORTABLE:
        raise ValueError(f"Cannot sort by {sort_by!r}; choose from {', '.join(SORTABLE)}")
    keys = ["strategy", *[g for g in group_by if g != "strategy"]]
    stats = grouped_stats(trades, keys, confidence_trades)
    if stats.empty:
        return pd.DataFrame(columns=[*keys, *COLUMNS])
    for c in COLUMNS:
        if c not in stats.columns:
            stats[c] = None
    stats = stats[stats["trades"] >= min_trades]
    stats = stats.sort_values(
        [sort_by, "trades"], ascending=[False, False], na_position="last", kind="stable"
    )
    out = stats[[*keys, *COLUMNS]].reset_index(drop=True)
    return out.head(top) if top else out


def matrix(
    trades: pd.DataFrame,
    columns: Sequence[str],
    *,
    value: str = "success_rate",
    min_trades: int = 0,
) -> pd.DataFrame:
    """Strategy rows x ``columns`` groups (joined with ``/``), cells = ``value``."""
    board = leaderboard(trades, columns, min_trades=min_trades)
    if board.empty:
        return pd.DataFrame()
    label = board[list(columns)].astype(str).agg(" / ".join, axis=1)
    return board.assign(group=label).pivot_table(
        index="strategy", columns="group", values=value, aggfunc="first"
    )
