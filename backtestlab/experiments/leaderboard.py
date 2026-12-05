"""The experiment leaderboard: one row per finished job, in-sample vs out-of-sample side by
side, ranked by out-of-sample performance (never by the in-sample number the params were
tuned on), with low-sample and overfit warnings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd

from backtestlab.experiments.optimise import edge, objective_value

SORT_KEYS = (
    "oos_objective",
    "oos_expectancy",
    "oos_profit_factor",
    "oos_success_rate",
    "oos_net_pnl",
    "wfa_efficiency",
    "is_objective",
)

VERDICT_ORDER = {"ROBUST": 0, "CAUTION": 1, "LOW SAMPLE": 2, "OVERFIT": 3, "NO TRADES": 4}

COLUMNS = (
    "strategy",
    "universe",
    "timeframe",
    "params",
    "is_trades",
    "is_success_rate",
    "is_expectancy",
    "is_profit_factor",
    "oos_trades",
    "oos_success_rate",
    "oos_expectancy",
    "oos_profit_factor",
    "oos_net_pnl",
    "success_drop",
    "wfa_efficiency",
    "wfa_consistency",
    "mc_dd_p95",
    "neighbour_ratio",
    "verdict",
    "flags",
    "is_objective",
    "oos_objective",
    "symbols",
    "job",
)


def row_for(job: Mapping[str, Any]) -> dict[str, Any] | None:
    """A leaderboard row from a finished job, or ``None`` when it produced no analysis."""
    res = job.get("result")
    if not res or res.get("status") != "ok":
        return None
    is_s, oos_s = res.get("is") or {}, res.get("oos") or {}
    obj = res.get("objective", "expectancy")
    sr_is, sr_oos = is_s.get("success_rate"), oos_s.get("success_rate")
    wfa = (res.get("wfa") or {}).get("summary") or {}
    mc = res.get("monte_carlo") or {}
    stab = res.get("stability") or {}
    searched = res.get("searched_params") or []
    params = {k: v for k, v in (res.get("params") or {}).items() if k in searched}
    return {
        "strategy": job["strategy"],
        "universe": job["universe"],
        "timeframe": job["timeframe"],
        "params": ", ".join(f"{k}={v}" for k, v in params.items()) or "(defaults)"
        if searched
        else "(fixed)",
        "is_trades": is_s.get("trades", 0),
        "is_success_rate": sr_is,
        "is_expectancy": is_s.get("expectancy"),
        "is_profit_factor": is_s.get("profit_factor"),
        "oos_trades": oos_s.get("trades", 0),
        "oos_success_rate": sr_oos,
        "oos_expectancy": oos_s.get("expectancy"),
        "oos_profit_factor": oos_s.get("profit_factor"),
        "oos_net_pnl": oos_s.get("net_pnl"),
        "success_drop": (sr_is - sr_oos) if sr_is is not None and sr_oos is not None else None,
        "wfa_efficiency": wfa.get("efficiency"),
        "wfa_consistency": wfa.get("consistency"),
        "mc_dd_p95": mc.get("dd_p95_pct"),
        "neighbour_ratio": stab.get("neighbour_ratio"),
        "verdict": res.get("verdict", ""),
        "flags": [f["code"] for f in res.get("flags", [])],
        "is_objective": objective_value(is_s, obj),
        "oos_objective": objective_value(oos_s, obj),
        "symbols": len(res.get("symbols") or []),
        "job": job["key"],
        "_edge": edge(obj, objective_value(oos_s, obj)),
    }


def leaderboard(
    jobs: Sequence[Mapping[str, Any]],
    *,
    sort_by: str = "oos_objective",
    top: int | None = None,
    hide: Sequence[str] = (),
    only: Sequence[str] = (),
    min_oos_trades: int = 0,
    strategy: str | None = None,
    universe: str | None = None,
    timeframe: str | None = None,
) -> pd.DataFrame:
    """Ranked rows; ``hide`` / ``only`` filter by verdict (e.g. ``hide=["OVERFIT"]``).

    Ranking puts jobs that traded out-of-sample first, best ``sort_by`` first; jobs with no
    value for it go last.
    """
    if sort_by not in SORT_KEYS:
        raise ValueError(f"Cannot sort by {sort_by!r}; choose from {', '.join(SORT_KEYS)}")
    rows = [r for j in jobs if j["status"] in ("DONE", "CACHED") and (r := row_for(j))]
    df = pd.DataFrame(rows, columns=[*COLUMNS, "_edge"])
    if df.empty:
        return df.drop(columns="_edge")
    hide_set, only_set = {h.upper() for h in hide}, {o.upper() for o in only}
    if hide_set:
        df = df[~df["verdict"].isin(hide_set)]
    if only_set:
        df = df[df["verdict"].isin(only_set)]
    if strategy:
        df = df[df["strategy"] == strategy]
    if universe:
        df = df[df["universe"].str.lower() == universe.lower()]
    if timeframe:
        df = df[df["timeframe"] == timeframe]
    df = df[df["oos_trades"] >= min_oos_trades]
    df = df.sort_values(
        [sort_by, "oos_trades"], ascending=[False, False], na_position="last", kind="stable"
    )
    df = df.drop(columns="_edge").reset_index(drop=True)
    return df.head(top) if top else df


def verdict_counts(jobs: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for j in jobs:
        res = j.get("result")
        if j["status"] in ("DONE", "CACHED") and res:
            v = res.get("verdict", "?")
            out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: VERDICT_ORDER.get(kv[0], 9)))
