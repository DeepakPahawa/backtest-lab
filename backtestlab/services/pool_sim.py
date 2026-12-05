"""Pool simulation: one shared cash pool trading a rule strategy's signals across a universe.

Ports the `hold` rule of the EMA 9/26 + RSI spec (docs in fii-tracker): buy at the signal bar's
close, sell the first later bar whose high reaches ``close * (1 + target%)`` (filled at exactly
that level), never stop out. Open trades wait and are carried at cost in the final pool.

Sizing (``split_all``): on a signal day, trades whose exit date is on or before that day are
settled first; then **all free cash is split equally** across that day's signals. ``split_half``
is the spec's cap (a signal takes at most 50% of free cash). A signal with under 1 rupee of
free cash is skipped.

The signals come from the strategy's own ``entry_long`` rule (so a changed rule or param changes
the simulation); the strategy's exits are ignored, replaced by the target.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from backtestlab.core import registry
from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.rules import COLUMNS, RuleStrategy
from backtestlab.services.common import ServiceError, clean, day_start, get_ctx
from backtestlab.services.universes import UniverseSelector, resolve_symbols

D1 = Timeframe.D1
Sizing = Literal["split_all", "split_half"]


class PoolSimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: str = "ema_rsi_cross"
    params: dict[str, Any] = Field(default_factory=dict)
    universe: UniverseSelector
    start: date | None = None
    end: date | None = None
    capital: float = Field(default=1_000_000.0, gt=0)
    targets: list[float] = Field(default_factory=lambda: [2.0, 3.0, 4.0, 5.0])
    sizing: Sizing = "split_all"
    ledger: bool = True


class _Series:
    """One symbol's daily bars as numpy arrays on its own dates."""

    def __init__(self, symbol: str, bars: pd.DataFrame, signal: np.ndarray) -> None:
        self.symbol = symbol
        self.dates = pd.DatetimeIndex(bars.index).tz_localize(None).normalize()
        self.high = bars["high"].to_numpy(float)
        self.close = bars["close"].to_numpy(float)
        self.signal = signal


def _signals(req: PoolSimRequest, symbols: list[str]) -> tuple[list[_Series], list[str]]:
    ctx = get_ctx()
    try:
        strategy = registry.strategies.create(req.strategy, req.params)
    except registry.UnknownPluginError as exc:
        raise ServiceError(str(exc), 404) from exc
    if not isinstance(strategy, RuleStrategy) or "entry_long" not in strategy.conditions:
        raise ServiceError(f"{req.strategy} has no entry_long rule to simulate", 422)
    primary = strategy.primary_timeframe() or D1
    start, end = day_start(req.start), day_start(req.end)
    exch = req.universe.exchange
    series: list[_Series] = []
    missing: list[str] = []
    for sym in symbols:
        info = ctx.store.series_info(f"{exch.value}:{sym}", primary.base)
        if info is None:
            missing.append(sym)
            continue
        bars = ctx.loader.load(info.instrument, primary, None, end)
        if bars.empty:
            missing.append(sym)
            continue
        prepared = strategy.prepare_frames(FrameSet(primary, {primary: bars}))
        flag = prepared[COLUMNS["entry_long"]].fillna(False).to_numpy(bool)
        if start is not None:
            flag = flag & (pd.DatetimeIndex(bars.index) >= start)
        series.append(_Series(sym, bars, flag))
    return series, missing


def _first_hit(s: _Series, i: int, goal: float) -> int | None:
    """Index of the first bar after ``i`` whose high reaches ``goal``."""
    hits = np.flatnonzero(s.high[i + 1 :] >= goal)
    return int(i + 1 + hits[0]) if hits.size else None


def _simulate(  # noqa: PLR0915
    series: list[_Series], target: float, capital: float, sizing: Sizing, ledger: bool
) -> dict[str, Any]:
    cal = sorted({d for s in series for d in s.dates})
    if not cal:
        raise ServiceError("No stored bars for the selected symbols", 422)
    pos = {d: n for n, d in enumerate(cal)}
    closes = {
        s.symbol: pd.Series(s.close, index=s.dates).reindex(cal).ffill().to_numpy() for s in series
    }
    by_day: dict[pd.Timestamp, list[tuple[_Series, int]]] = {}
    n_signals = 0
    for s in series:
        for i in np.flatnonzero(s.signal):
            by_day.setdefault(s.dates[i], []).append((s, int(i)))
            n_signals += 1

    cash = capital
    cash_delta = np.zeros(len(cal) + 1)  # cash change on each calendar day
    held = np.zeros(len(cal))  # market value of open trades at each day's close
    open_trades: list[dict[str, Any]] = []
    done: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    skipped = 0

    def settle(upto: pd.Timestamp) -> None:
        nonlocal cash
        for t in [t for t in open_trades if t["exit_date"] <= upto]:
            open_trades.remove(t)
            cash += t["sell_value"]
            done.append(t)

    for day in sorted(by_day):
        settle(day)
        todays = by_day[day]
        n = len(todays)
        share = 1.0 / n if sizing == "split_all" else min(1.0 / n, 0.5)
        free = cash
        pool_before = cash + sum(t["invested"] for t in open_trades)
        for s, i in sorted(todays, key=lambda x: x[0].symbol):
            entry = float(s.close[i])
            invested = round(free * share, 2)
            row: dict[str, Any] = {
                "date": day.date().isoformat(),
                "symbol": s.symbol,
                "buy_price": round(entry, 4),
                "pool_before": round(pool_before, 2),
            }
            if free < 1 or invested < 1 or invested > cash + 1e-9:
                skipped += 1
                rows.append({**row, "status": "SKIPPED (no free cash)"})
                continue
            cash -= invested
            units = invested / entry
            goal = entry * (1 + target / 100)
            j = _first_hit(s, i, goal)
            d0 = pos[day]
            trade = {
                "symbol": s.symbol,
                "entry_date": day,
                "invested": invested,
                "units": units,
                "exit_date": s.dates[j] if j is not None else pd.Timestamp.max,
                "sell_value": units * goal,
                "days": (pos[s.dates[j]] - d0) if j is not None else None,
            }
            cash_delta[d0] -= invested
            end = pos[s.dates[j]] if j is not None else len(cal)
            held[d0:end] += units * closes[s.symbol][d0:end]
            if j is not None:
                cash_delta[pos[s.dates[j]]] += trade["sell_value"]
            open_trades.append(trade)
            rows.append(
                {
                    **row,
                    "status": "TARGET" if j is not None else "OPEN",
                    "invested": invested,
                    "exit_date": s.dates[j].date().isoformat() if j is not None else None,
                    "days_held": trade["days"],
                    "sell_value": round(trade["sell_value"], 2) if j is not None else None,
                    "profit": round(trade["sell_value"] - invested, 2) if j is not None else None,
                }
            )
    taken = [r for r in rows if r["status"] != "SKIPPED (no free cash)"]
    closed = [r for r in taken if r["status"] == "TARGET"]
    still_open = [r for r in taken if r["status"] == "OPEN"]

    equity = capital + np.cumsum(cash_delta[:-1]) + held
    peak = np.maximum.accumulate(equity)
    max_dd = float(((equity - peak) / peak).min() * 100)
    final = capital + sum(r["profit"] for r in closed)
    first_buy = pd.Timestamp(taken[0]["date"]) if taken else cal[0]
    years = max((cal[-1] - first_buy).days / 365.25, 1 / 365.25)
    cagr = ((final / capital) ** (1 / years) - 1) * 100 if final > 0 else None
    days = [r["days_held"] for r in closed]

    by_year: dict[int, dict[str, Any]] = {}
    for r in rows:
        y = int(r["date"][:4])
        by_year.setdefault(y, {"year": y, "signals": 0, "taken": 0, "skipped": 0, "profit": 0.0})
        by_year[y]["signals"] += 1
        by_year[y]["skipped" if r["status"].startswith("SKIPPED") else "taken"] += 1
    for r in closed:
        y = int(r["exit_date"][:4])
        by_year.setdefault(y, {"year": y, "signals": 0, "taken": 0, "skipped": 0, "profit": 0.0})
        by_year[y]["profit"] += r["profit"]
    by_symbol: dict[str, dict[str, Any]] = {}
    for r in taken:
        e = by_symbol.setdefault(r["symbol"], {"symbol": r["symbol"], "trades": 0, "profit": 0.0})
        e["trades"] += 1
        e["profit"] += r.get("profit") or 0.0

    step = max(1, len(cal) // 600)
    curve = [
        {"date": cal[k].date().isoformat(), "pool": round(float(equity[k]), 2)}
        for k in range(0, len(cal), step)
    ]
    return {
        "target_pct": target,
        "summary": {
            "signals": n_signals,
            "trades": len(taken),
            "skipped": skipped,
            "open": len(still_open),
            "target_exits": len(closed),
            "final_pool": round(final, 2),
            "total_return_pct": round((final / capital - 1) * 100, 2),
            "cagr_pct": None if cagr is None else round(cagr, 2),
            "avg_days_held": round(float(np.mean(days)), 1) if days else None,
            "max_days_held": max(days) if days else None,
            "max_drawdown_pct": round(max_dd, 2),
            "first_buy": taken[0]["date"] if taken else None,
            "last_bar": cal[-1].date().isoformat(),
        },
        "equity": curve,
        "by_year": [{**v, "profit": round(v["profit"], 2)} for _, v in sorted(by_year.items())],
        "by_symbol": sorted(
            ({**v, "profit": round(v["profit"], 2)} for v in by_symbol.values()),
            key=lambda v: -v["profit"],
        ),
        "ledger": rows if ledger else [],
    }


def run_pool_sim(req: PoolSimRequest) -> dict[str, Any]:
    ctx = get_ctx()
    symbols = resolve_symbols(ctx, req.universe)
    if not symbols:
        raise ServiceError("The selected universe has no symbols", 422)
    if not req.targets or any(t <= 0 for t in req.targets):
        raise ServiceError("targets must be positive percentages", 422)
    series, missing = _signals(req, symbols)
    if not series:
        shown = ", ".join(missing[:10]) + (" ..." if len(missing) > 10 else "")
        raise ServiceError(
            f"None of the {len(missing)} selected symbols has stored daily data ({shown}). "
            "Fetch it on the Data page, or: backtestlab data fetch --interval day --symbols ...",
            422,
        )
    results = [
        _simulate(series, t, req.capital, req.sizing, req.ledger) for t in sorted(set(req.targets))
    ]
    return clean(
        {
            "strategy": req.strategy,
            "sizing": req.sizing,
            "capital": req.capital,
            "symbols": [s.symbol for s in series],
            "missing": missing,
            "results": results,
        }
    )
