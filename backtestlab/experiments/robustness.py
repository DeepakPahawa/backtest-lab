"""Robustness checks that guard against overfitting.

* :func:`monte_carlo` shuffles the order of a trade list to get a drawdown *distribution*
  instead of the single drawdown history happened to produce.
* :func:`stability` turns a search's trials into a 2-D parameter heatmap and asks whether the
  chosen params sit on a plateau or on an isolated spike.
* :func:`walk_forward_summary` condenses walk-forward windows (rolling in-sample optimise ->
  out-of-sample test) into an efficiency and a consistency number.
* :func:`assess` turns all of it into flags and one verdict.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from backtestlab.experiments.optimise import Trial, edge, objective_value
from backtestlab.experiments.spec import Thresholds

# --------------------------------------------------------------------------- Monte Carlo


def max_drawdown_pct(pnl: np.ndarray, capital: float) -> float:
    """Worst peak-to-trough fall of ``capital + cumulative P&L``, in percent (>= 0)."""
    eq = np.concatenate(([capital], capital + np.cumsum(pnl)))
    peak = np.maximum.accumulate(eq)
    with np.errstate(divide="ignore", invalid="ignore"):
        dd = np.where(peak > 0, (peak - eq) / peak, 1.0)
    return float(100.0 * dd.max())


def monte_carlo(
    pnl: Sequence[float], capital: float, runs: int = 1000, seed: int = 0
) -> dict[str, Any] | None:
    """Max-drawdown distribution over ``runs`` random orderings of ``pnl`` (rupees per trade,
    in the order they closed). Total P&L is the same in every ordering; only the path differs.

    ``actual_dd_pct`` is the drawdown of the real order; ``actual_percentile`` is the share of
    shuffles with a drawdown at or below it (low = the real order was luckier than most).
    ``None`` with fewer than 5 trades.
    """
    arr = np.asarray(pnl, dtype=float)
    n = len(arr)
    if n < 5 or capital <= 0:
        return None
    rng = np.random.default_rng(seed)
    dds = np.empty(runs)
    block = max(1, min(runs, 2_000_000 // n))
    done = 0
    while done < runs:
        k = min(block, runs - done)
        paths = rng.permuted(np.tile(arr, (k, 1)), axis=1)
        eq = np.concatenate((np.full((k, 1), capital), capital + np.cumsum(paths, axis=1)), axis=1)
        peak = np.maximum.accumulate(eq, axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            dd = np.where(peak > 0, (peak - eq) / peak, 1.0)
        dds[done : done + k] = 100.0 * dd.max(axis=1)
        done += k
    actual = max_drawdown_pct(arr, capital)
    return {
        "runs": runs,
        "trades": n,
        "total_pnl": float(arr.sum()),
        "actual_dd_pct": actual,
        "actual_percentile": float(100.0 * np.mean(dds <= actual + 1e-12)),
        "dd_p50_pct": float(np.percentile(dds, 50)),
        "dd_p95_pct": float(np.percentile(dds, 95)),
        "dd_p99_pct": float(np.percentile(dds, 99)),
        "dd_max_pct": float(dds.max()),
    }


# --------------------------------------------------------------------------- stability


def _axis_values(trials: Sequence[Trial], name: str) -> list[Any]:
    seen: list[Any] = []
    for t in trials:
        v = t.params.get(name)
        if v not in seen:
            seen.append(v)
    try:
        return sorted(seen)
    except TypeError:
        return seen


def pick_axes(trials: Sequence[Trial], wanted: Sequence[str] = ()) -> list[str]:
    """Heatmap axes: the requested params, else the first two that actually vary."""
    if not trials:
        return []
    names = list(trials[0].params)
    if wanted:
        return [w for w in wanted if w in names][:2]
    return [n for n in names if len(_axis_values(trials, n)) > 1][:2]


def stability(
    trials: Sequence[Trial],
    best: Trial | None,
    objective: str,
    axes: Sequence[str],
) -> dict[str, Any] | None:
    """Objective over two params (max over every other param, ``None`` where untried), and
    how the chosen params compare with their neighbours.

    ``neighbour_ratio`` = mean edge of the best cell's grid neighbours (floored at 0) / the
    best cell's edge: near 1 is a plateau, near 0 an isolated spike. ``positive_share`` = share
    of eligible trials with a positive edge. ``None`` when there is no param to vary.
    """
    scored = [t for t in trials if t.eligible and t.score is not None]
    if not axes or not scored or best is None:
        return None
    xa = axes[0]
    ya = axes[1] if len(axes) > 1 else None
    xs = _axis_values(trials, xa)
    ys = _axis_values(trials, ya) if ya else [None]
    z: list[list[float | None]] = [[None] * len(xs) for _ in ys]
    for t in scored:
        i = xs.index(t.params.get(xa))
        j = ys.index(t.params.get(ya)) if ya else 0
        assert t.score is not None
        cur = z[j][i]
        if cur is None or t.score > cur:
            z[j][i] = t.score
    bi = xs.index(best.params.get(xa))
    bj = ys.index(best.params.get(ya)) if ya else 0
    best_edge = edge(objective, z[bj][bi])
    nbrs: list[float] = []
    for dj, di in ((0, -1), (0, 1), (-1, 0), (1, 0)):
        j, i = bj + dj, bi + di
        if 0 <= j < len(ys) and 0 <= i < len(xs) and z[j][i] is not None:
            e = edge(objective, z[j][i])
            assert e is not None
            nbrs.append(max(e, 0.0))
    ratio: float | None = None
    if best_edge is not None and best_edge > 0 and nbrs:
        ratio = float(np.mean(nbrs) / best_edge)
    positive = [(edge(objective, t.score) or 0.0) > 0 for t in scored if t.score is not None]
    return {
        "x_param": xa,
        "y_param": ya,
        "x": xs,
        "y": ys,
        "z": z,
        "best": [bi, bj],
        "neighbour_ratio": ratio,
        "neighbours": len(nbrs),
        "positive_share": float(np.mean(positive)) if positive else None,
        "cells_tried": int(sum(v is not None for row in z for v in row)),
    }


# --------------------------------------------------------------------------- walk-forward


def walk_forward_summary(
    windows: Sequence[Mapping[str, Any]], pooled_oos: Mapping[str, Any], objective: str
) -> dict[str, Any]:
    """Efficiency = pooled OOS edge / mean in-sample edge of the chosen params (1.0: out of
    sample held up fully); consistency = share of windows with a positive OOS edge."""
    is_edges = [e for w in windows if (e := edge(objective, w.get("is_score"))) is not None]
    oos_edges = [
        e
        for w in windows
        if w.get("oos_trades", 0) and (e := edge(objective, w.get("oos_score"))) is not None
    ]
    pooled = edge(objective, objective_value(pooled_oos, objective))
    mean_is = float(np.mean(is_edges)) if is_edges else None
    eff = pooled / mean_is if pooled is not None and mean_is and mean_is > 0 else None
    cons = float(np.mean([e > 0 for e in oos_edges])) if oos_edges else None
    return {
        "windows": len(windows),
        "traded_windows": len(oos_edges),
        "mean_is_edge": mean_is,
        "pooled_oos_edge": pooled,
        "efficiency": eff,
        "consistency": cons,
    }


# --------------------------------------------------------------------------- flags


@dataclass(frozen=True)
class Flag:
    code: str
    severity: str
    """``overfit`` (evidence the edge does not hold out of sample), ``caution`` (weak
    evidence either way), ``info``."""
    message: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


VERDICTS = ("ROBUST", "CAUTION", "LOW SAMPLE", "OVERFIT", "NO TRADES", "NO DATA", "ERROR")


def _decided(stats: Mapping[str, Any]) -> int:
    return int(stats.get("successes") or 0) + int(stats.get("failures") or 0)


def assess(  # noqa: PLR0912 - one flag per check reads best in sequence
    *,
    is_stats: Mapping[str, Any],
    oos_stats: Mapping[str, Any],
    objective: str,
    min_trades: int,
    thresholds: Thresholds,
    no_eligible: bool = False,
    wfa: Mapping[str, Any] | None = None,
    stab: Mapping[str, Any] | None = None,
    mc: Mapping[str, Any] | None = None,
) -> tuple[list[Flag], str]:
    """Flags and the verdict for one job.

    Verdict: ``NO TRADES`` (nothing traded in or out of sample); ``OVERFIT`` (an overfit-class
    flag with at least ``min_oos_decided`` OOS decided trades); ``LOW SAMPLE`` (too few OOS
    trades to tell, with or without a suspicious flag); ``CAUTION`` (other flags); else
    ``ROBUST``.
    """
    t = thresholds
    flags: list[Flag] = []
    n_is, n_oos = int(is_stats.get("trades") or 0), int(oos_stats.get("trades") or 0)
    if n_is == 0 or n_oos == 0:
        which = (
            "in-sample and out-of-sample"
            if n_is == 0 and n_oos == 0
            else ("in-sample" if n_is == 0 else "out-of-sample")
        )
        flags.append(Flag("no_trades", "caution", f"No trades {which}"))
        return flags, "NO TRADES"
    if no_eligible:
        flags.append(
            Flag(
                "no_eligible_params",
                "caution",
                f"No parameter set reached {min_trades} in-sample trades; defaults used",
            )
        )
    d_is, d_oos = _decided(is_stats), _decided(oos_stats)
    if d_is < min_trades:
        flags.append(
            Flag(
                "low_sample_is", "caution", f"Only {d_is} decided in-sample trades (< {min_trades})"
            )
        )
    low_oos = d_oos < t.min_oos_trades
    if low_oos:
        flags.append(
            Flag(
                "low_sample_oos",
                "caution",
                f"Only {d_oos} decided out-of-sample trades (< {t.min_oos_trades}): "
                "success rate is not reliable",
            )
        )
    e_is = edge(objective, objective_value(is_stats, objective))
    if e_is is not None and e_is <= 0:
        flags.append(
            Flag(
                "no_edge", "caution", f"Even the best in-sample params have no positive {objective}"
            )
        )
    sr_is, sr_oos = is_stats.get("success_rate"), oos_stats.get("success_rate")
    if sr_is is not None and sr_oos is not None and sr_is - sr_oos >= t.max_success_drop_pts:
        flags.append(
            Flag(
                "oos_success_drop",
                "overfit",
                f"Success rate fell from {sr_is:.1f}% in-sample to {sr_oos:.1f}% out-of-sample "
                f"(-{sr_is - sr_oos:.1f} pts, limit {t.max_success_drop_pts:g})",
            )
        )
    e_oos = edge(objective, objective_value(oos_stats, objective))
    if e_is is not None and e_oos is not None and e_is > 0 >= e_oos:
        flags.append(
            Flag(
                "oos_edge_lost",
                "overfit",
                f"{objective} is positive in-sample but not out-of-sample",
            )
        )
    if wfa:
        eff, cons = wfa.get("efficiency"), wfa.get("consistency")
        if eff is not None and eff < t.min_wfa_efficiency:
            flags.append(
                Flag(
                    "wfa_low_efficiency",
                    "overfit",
                    f"Walk-forward efficiency {eff:.2f} (< {t.min_wfa_efficiency:g}): "
                    "out-of-sample keeps little of the in-sample edge",
                )
            )
        if cons is not None and cons < t.min_wfa_consistency:
            flags.append(
                Flag(
                    "wfa_inconsistent",
                    "caution",
                    f"Only {cons:.0%} of walk-forward windows were profitable out-of-sample",
                )
            )
    if (
        stab
        and stab.get("neighbour_ratio") is not None
        and (stab["neighbour_ratio"] < t.min_neighbour_ratio)
    ):
        flags.append(
            Flag(
                "unstable_params",
                "caution",
                f"Neighbouring params keep only {stab['neighbour_ratio']:.0%} of the best "
                "edge: the optimum is a spike, not a plateau",
            )
        )
    if mc and mc["dd_p95_pct"] >= t.mc_dd_p95_limit_pct:
        flags.append(
            Flag(
                "mc_drawdown_risk",
                "caution",
                f"Monte Carlo 95th-percentile drawdown {mc['dd_p95_pct']:.1f}% "
                f"(limit {t.mc_dd_p95_limit_pct:g}%)",
            )
        )
    overfit = any(f.severity == "overfit" for f in flags)
    if overfit and d_oos >= t.min_oos_decided:
        return flags, "OVERFIT"
    if low_oos:
        return flags, "LOW SAMPLE"
    if flags:
        return flags, "CAUTION"
    return flags, "ROBUST"


def finite(x: Any) -> float | None:
    if x is None:
        return None
    f = float(x)
    return None if math.isnan(f) or math.isinf(f) else f
