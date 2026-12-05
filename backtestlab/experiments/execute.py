"""Run one job (strategy x universe x timeframe): optimise in-sample, test out-of-sample, walk
forward, Monte Carlo, parameter stability, then flag overfitting.

Look-ahead rules: the search only ever sees bars that closed before the out-of-sample start
(:func:`~backtestlab.experiments.windows.slice_frames`); the chosen params are then run on the
out-of-sample window with the in-sample bars as indicator warm-up. Each window run starts with
fresh capital, so no result leaks through a compounding equity path.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pandas as pd
from pydantic import ValidationError

from backtestlab.core import registry
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.backtester import Backtester, EngineConfig
from backtestlab.engine.mtf import TimeframePlan
from backtestlab.engine.runner import RunError
from backtestlab.experiments import robustness as rb
from backtestlab.experiments.optimise import (
    InvalidParamsError,
    SearchResult,
    SearchSpace,
    objective_value,
    pick_best,
    run_search,
)
from backtestlab.experiments.plan import JobPlan
from backtestlab.experiments.spec import ExperimentSpec, SearchSettings
from backtestlab.experiments.windows import (
    Window,
    slice_frames,
    split_windows,
    walk_forward_windows,
)
from backtestlab.indicators.cache import IndicatorCache
from backtestlab.results.metrics import equity_stats, trade_stats
from backtestlab.results.store import trade_row

Progress = Callable[[str], None]
Frames = dict[Timeframe, pd.DataFrame]
SymbolData = tuple[Instrument, Frames]

STAT_KEYS = (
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
    "wins",
)
EQUITY_KEYS = ("total_return_pct", "max_drawdown_pct", "sharpe")


def compact(stats: dict[str, Any]) -> dict[str, Any]:
    """The statistics kept per window (JSON-safe: NaN / inf become ``None``)."""
    out: dict[str, Any] = {}
    for k in (*STAT_KEYS, *EQUITY_KEYS):
        v = stats.get(k)
        out[k] = rb.finite(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v
    out.setdefault("trades", 0)
    return out


# --------------------------------------------------------------------------- data


class DataProvider:
    """Loads bars for a symbol (all timeframes a plan needs) with a small LRU cache, so the
    strategies of one universe share loads."""

    def __init__(self, ctx: Any, exchange: str, max_items: int = 96) -> None:
        self.ctx = ctx
        self.exchange = exchange
        self._cache: OrderedDict[tuple[str, tuple[str, ...], str], SymbolData | None] = (
            OrderedDict()
        )
        self._max = max_items

    def load(self, symbol: str, tfs: tuple[Timeframe, ...], end: pd.Timestamp) -> SymbolData | None:
        key = (symbol, tuple(t.value for t in tfs), end.isoformat())
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        c = self.ctx
        ikey = f"{self.exchange}:{symbol.upper()}"
        frames: Frames = {}
        inst: Instrument | None = None
        out: SymbolData | None = None
        for tf in tfs:
            info = c.store.series_info(ikey, tf.base)
            if info is None:
                frames = {}
                break
            frames[tf] = c.loader.load(info.instrument, tf, None, end.to_pydatetime())
            if tf is tfs[0]:
                inst = info.instrument
        if frames and inst is not None and len(frames[tfs[0]]):
            out = (inst, frames)
        self._cache[key] = out
        if len(self._cache) > self._max:
            self._cache.popitem(last=False)
        return out


# --------------------------------------------------------------------------- window runs


@dataclass
class WindowRun:
    trades: pd.DataFrame
    stats: dict[str, Any]
    capital: float


class WindowRunner:
    """Backtests a strategy with given params over a window, on the job's pooled symbols."""

    def __init__(
        self,
        strategy: str,
        items: list[SymbolData],
        primary: Timeframe,
        cfg: EngineConfig,
        *,
        fast: bool,
    ) -> None:
        self.strategy = strategy
        self.items = items
        self.primary = primary
        self.cfg = cfg
        self.fast = fast
        self.cache = IndicatorCache()
        self._sliced: dict[str, list[SymbolData]] = {}

    def _data(self, end: pd.Timestamp) -> list[SymbolData]:
        key = end.isoformat()
        if key not in self._sliced:
            self._sliced[key] = [(inst, slice_frames(f, end)) for inst, f in self.items]
        return self._sliced[key]

    def run(self, params: dict[str, Any], win: Window, *, equity: bool = False) -> WindowRun:
        try:
            strat = registry.strategies.create(self.strategy, params)
        except ValidationError as exc:
            raise InvalidParamsError(str(exc)) from exc
        capital = self.cfg.initial_capital * len(self.items)
        try:
            res = Backtester(self.cfg).run(
                strat,
                self._data(win.end),
                timeframe=self.primary,
                start=win.start_dt,
                cache=self.cache,
                fast=self.fast,
            )
        except RunError:
            return WindowRun(pd.DataFrame(), compact({"trades": 0}), capital)
        rows = [trade_row("", t, None) for t in res.trades]
        trades = pd.DataFrame(rows)
        stats = trade_stats(trades) if len(trades) else {"trades": 0}
        if equity and len(res.equity):
            stats = {**stats, **equity_stats(res.equity, res.initial_capital)}
        return WindowRun(trades, compact(stats), res.initial_capital)


def _pnl_in_order(trades: pd.DataFrame) -> list[float]:
    if trades.empty:
        return []
    return trades.sort_values("exit_time", kind="stable")["net_pnl"].astype(float).tolist()


def _search(
    runner: WindowRunner,
    space: SearchSpace,
    settings: SearchSettings,
    win: Window,
    *,
    min_trades: int,
    tick: Callable[[int], None] | None = None,
) -> SearchResult:
    count = 0

    def evaluate(params: dict[str, Any]) -> dict[str, Any]:
        nonlocal count
        out = runner.run(params, win).stats
        count += 1
        if tick:
            tick(count)
        return out

    return run_search(space, settings, evaluate, min_trades=min_trades)


# --------------------------------------------------------------------------- the job


def execute_job(
    spec: ExperimentSpec, plan: JobPlan, data: DataProvider, progress: Progress | None = None
) -> dict[str, Any]:
    """Run one job and return its JSON-safe result (``status`` ``ok`` or ``no_data``)."""
    say = progress or (lambda _m: None)
    tf = Timeframe(plan.timeframe)
    fixed_strategy = registry.strategies.create(plan.strategy, plan.space.fixed)
    tplan = TimeframePlan.for_strategy(fixed_strategy, tf)
    cfg = EngineConfig.model_validate(spec.engine)
    is_win, oos_win = split_windows(spec)
    whole_end = oos_win.end

    items: list[SymbolData] = []
    missing: list[str] = []
    for sym in plan.symbols:
        got = data.load(sym, tplan.all, whole_end)
        if got is None:
            missing.append(sym)
        else:
            items.append(got)
    base: dict[str, Any] = {
        "status": "ok",
        "symbols": [i.tradingsymbol for i, _ in items],
        "symbols_missing": missing,
        "windows": {"is": is_win.to_json(), "oos": oos_win.to_json()},
        "objective": spec.search.objective,
    }
    if not items:
        return {
            **base,
            "status": "no_data",
            "verdict": "NO DATA",
            "flags": [],
            "reason": (f"no stored {tf.base.value} bars for any of {len(plan.symbols)} symbols"),
        }

    runner = WindowRunner(plan.strategy, items, tplan.primary, cfg, fast=spec.fast)
    obj, min_trades = spec.search.objective, spec.search.min_trades
    searched = bool(plan.space.dims)

    # ---- in-sample search
    total = len(plan.space.combos()) if spec.search.method == "grid" else spec.search.samples
    say(f"in-sample search 0/{total}")
    search = _search(
        runner,
        plan.space,
        spec.search,
        is_win,
        min_trades=min_trades,
        tick=lambda n: say(f"in-sample search {n}/{total}") if n % 5 == 0 else None,
    )
    if searched:
        best = search.best
        chosen = plan.space.full(best.params) if best else dict(plan.space.fixed)
        no_eligible = best is None
    else:
        chosen, no_eligible = dict(plan.space.fixed), False

    # ---- final in-sample and out-of-sample runs with the chosen params
    say("out-of-sample test")
    is_run = runner.run(chosen, is_win, equity=True)
    oos_run = runner.run(chosen, oos_win, equity=True)

    # ---- walk-forward
    wfa: dict[str, Any] | None = None
    if spec.walk_forward.enabled and searched:
        wfa = _walk_forward(spec, plan, runner, say)

    # ---- Monte Carlo
    mc: dict[str, Any] | None = None
    if spec.monte_carlo.enabled:
        say("monte carlo")
        pick = {"oos": [oos_run], "is": [is_run], "all": [is_run, oos_run]}[spec.monte_carlo.trades]
        trades = (
            pd.concat([r.trades for r in pick if len(r.trades)], ignore_index=True)
            if any(len(r.trades) for r in pick)
            else pd.DataFrame()
        )
        mc = rb.monte_carlo(
            _pnl_in_order(trades),
            sum(r.capital for r in pick) / len(pick),
            spec.monte_carlo.runs,
            spec.monte_carlo.seed,
        )
        if mc is not None:
            mc["on"] = spec.monte_carlo.trades

    # ---- parameter stability
    stab = None
    if searched:
        axes = rb.pick_axes(search.trials, spec.heatmap.params)
        stab = rb.stability(search.trials, search.best, obj, axes)

    flags, verdict = rb.assess(
        is_stats=is_run.stats,
        oos_stats=oos_run.stats,
        objective=obj,
        min_trades=min_trades,
        thresholds=spec.thresholds,
        no_eligible=no_eligible,
        wfa=wfa["summary"] if wfa else None,
        stab=stab,
        mc=mc,
    )
    return {
        **base,
        "params": chosen,
        "searched_params": list(plan.space.dims),
        "search": {
            "method": spec.search.method if searched else "none",
            "evaluated": len(search.trials),
            "eligible": search.n_eligible,
            "invalid": search.invalid,
            "total_space": plan.space.size,
        },
        "is": is_run.stats,
        "oos": oos_run.stats,
        "wfa": wfa,
        "monte_carlo": mc,
        "stability": stab,
        "trials": [
            {
                "params": t.params,
                "score": rb.finite(t.score),
                "trades": int(t.stats.get("trades") or 0),
                "eligible": t.eligible,
            }
            for t in search.trials
        ],
        "flags": [f.to_dict() for f in flags],
        "verdict": verdict,
    }


def _walk_forward(
    spec: ExperimentSpec, plan: JobPlan, runner: WindowRunner, say: Progress
) -> dict[str, Any] | None:
    pairs = walk_forward_windows(spec)
    if not pairs:
        return {
            "summary": rb.walk_forward_summary([], {"trades": 0}, spec.search.objective),
            "windows": [],
            "pooled_oos": compact({"trades": 0}),
            "note": "period too short for the walk-forward windows",
        }
    obj = spec.search.objective
    whole_is = split_windows(spec)[0]
    rows: list[dict[str, Any]] = []
    oos_trades: list[pd.DataFrame] = []
    oos_capital = 0.0
    for k, (iw, ow) in enumerate(pairs, 1):
        say(f"walk-forward {k}/{len(pairs)}")
        scale = (iw.end - iw.start) / (whole_is.end - whole_is.start)
        floor = max(5, round(spec.search.min_trades * scale))
        res = _search(runner, plan.space, spec.search, iw, min_trades=floor)
        row: dict[str, Any] = {"is": iw.to_json(), "oos": ow.to_json(), "min_trades": floor}
        best = pick_best(res.trials)
        if best is None:
            row |= {
                "params": None,
                "is_score": None,
                "is_trades": 0,
                "oos_trades": 0,
                "oos_score": None,
                "oos_success_rate": None,
            }
            rows.append(row)
            continue
        out = runner.run(plan.space.full(best.params), ow)
        if len(out.trades):
            oos_trades.append(out.trades)
        oos_capital = out.capital
        row |= {
            "params": best.params,
            "is_score": rb.finite(best.score),
            "is_trades": int(best.stats.get("trades") or 0),
            "oos_trades": int(out.stats.get("trades") or 0),
            "oos_score": rb.finite(objective_value(out.stats, obj)),
            "oos_success_rate": out.stats.get("success_rate"),
        }
        rows.append(row)
    pooled = pd.concat(oos_trades, ignore_index=True) if oos_trades else pd.DataFrame()
    pooled_stats = compact(trade_stats(pooled) if len(pooled) else {"trades": 0})
    return {
        "summary": rb.walk_forward_summary(rows, pooled_stats, obj),
        "windows": rows,
        "pooled_oos": pooled_stats,
        "oos_capital": oos_capital,
    }


__all__ = ["DataProvider", "WindowRunner", "compact", "execute_job"]
