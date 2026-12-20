"""Stock Trend Plan: the ETF trend plan strategy, run on the NIFTY 500 stocks, read by sector.

It is the same simulation as ``etf_trend_plan`` (same signal, slots, sizing, fills at the next
open, no lookahead) with these differences:

* **Exits come from the strategy** (``trend_exits``): its stop, trailing stop, target, rule exit
  and time exit. The page passes no target: a stock that never exits stays open at its close.

* **Universe**: the NIFTY 500 stocks that have stored daily bars. Each stock carries its NSE
  sector (``data/sector_map``), shown in every trade row and summed up in ``by_sector``.
* **Market filter**: the NIFTY 50 *index* (Yahoo daily file under ``vendor/yahoo/NSE/NIFTY_50``,
  else NIFTYBEES) must close above its ``nifty_sma``-day SMA on the signal day.
* **Price floor**: a signal needs the stock to close at or above ``min_price`` (default ₹10).
* **Charges**: Zerodha delivery charges with equity STT of 0.1% on both the buy and the sell
  (the ETF page charges only the fund-unit STT on the sell).

``by_sector`` judges the signals themselves, not just the fund: every signal (taken or missed)
is replayed as if bought at the next open and sold by the strategy's exits, so a sector is not
penalised for a full portfolio. Win rate = replayed signals that exited at a profit, of those that
have exited; days = sessions from the buy to the exit.
Membership is today's NIFTY 500, so stocks that dropped out of the index are absent
(survivorship bias): treat the sector ranking as indicative.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from functools import lru_cache
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import ConfigDict, Field

from backtestlab.core import registry
from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.sector_map import INDICES
from backtestlab.sdk.rules import COLUMNS, VALUES
from backtestlab.services import etf_trend_plan as etf
from backtestlab.services.common import ServiceError, clean, day_start, get_ctx
from backtestlab.services.etf_topn import BENCHMARK, Charges, _schedule
from backtestlab.services.fvg_gap import GAP_KEYS, attach_gaps, fvg_call, gap_columns
from backtestlab.services.trend_exit_choice import overlay, panel_key
from backtestlab.services.trend_exits import ExitPlan
from backtestlab.services.trend_options import (
    STOCK_DEFAULT_STRATEGY,
    StrategyChoice,
    build_strategy,
    filters_key,
    options,
    params_key,
    parse_filters_key,
    window,
)
from backtestlab.services.universes import UniverseSelector, resolve_items, sector_map

D1 = Timeframe.D1
UNIVERSE = "NIFTY500"
STT_PCT = 0.1  # equity delivery STT, both sides
NIFTY_FILE = ("vendor", "yahoo", "NSE", "NIFTY_50", "day.csv")


class StockTrendPlanRequest(StrategyChoice):
    model_config = ConfigDict(extra="forbid")

    strategy: str = Field(default=STOCK_DEFAULT_STRATEGY, description="Saved daily rule strategy")
    capital: float = Field(default=1_000_000.0, gt=0)
    position_pct: float = Field(default=10.0, gt=0, le=100, description="% of fund per trade")
    symbols: list[str] | None = Field(default=None, description="Stocks to trade (default: all).")
    sectors: list[str] | None = Field(default=None, description="Only these sectors (all).")
    min_price: float = Field(
        default=10.0, ge=0, description="Ignore signals on a stock closing below this (₹)"
    )
    rank_by: Literal["turnover", "momentum"] = Field(
        default="turnover",
        description="Who gets a free slot first when several stocks signal on the same day: "
        "the most traded, or the strongest momentum (rate of change over the strategy's "
        "`mom_len`, 126 bars if it has none)",
    )
    max_missed: int = Field(
        default=1000,
        ge=0,
        le=200_000,
        description="Most recent missed signals to list in the ledger (all are counted and "
        "summed in by_sector). A full NIFTY 500 run misses tens of thousands, ~50 MB of JSON.",
    )
    nifty_filter: bool = True
    nifty_sma: int = Field(default=50, ge=2, le=400)
    costs: bool = True


class StockCharges(Charges):
    """Delivery charges of a stock: the ETF schedule without fund-unit STT, plus 0.1% STT."""

    def __call__(self, value: float, *, buy: bool, on: date, equity_etf: bool) -> float:
        base = super().__call__(value, buy=buy, on=on, equity_etf=False)
        if self.schedule is None or value <= 0:
            return base
        return base + round(value * STT_PCT / 100.0, self.schedule.round_to)


def _nifty_series(ctx: Any) -> pd.Series | None:
    path = ctx.settings.data_dir.joinpath(*NIFTY_FILE)
    if not path.exists():
        return None
    df = pd.read_csv(path, parse_dates=["date"])
    s = pd.Series(df["close"].to_numpy(float), index=pd.DatetimeIndex(df["date"]).normalize())
    return s[~s.index.duplicated(keep="last")].sort_index()


@lru_cache(maxsize=2)
def _panel(
    symbols: tuple[str, ...],
    strategy_name: str,
    params: str,
    filters: str = "",
    exit_key: str = "",
) -> etf.Panel:
    ctx = get_ctx()
    strategy = build_strategy(
        strategy_name, json.loads(params), *parse_filters_key(filters), exit_rule=exit_key
    )
    plan = ExitPlan.from_strategy(strategy)
    mom_len = int(getattr(strategy.params, "mom_len", 126))
    sectors = {r["symbol"]: r["sector"] or "Unclassified" for r in _rows(ctx)}
    frames: dict[str, pd.DataFrame] = {}
    missing: list[str] = []
    for sym in symbols:
        info = ctx.store.series_info(f"NSE:{sym}", D1.base)
        bars = None if info is None else ctx.loader.load(info.instrument, D1, None, None)
        if bars is None or bars.empty:
            missing.append(sym)
            continue
        prepared = strategy.prepare_frames(FrameSet(D1, {D1: bars}))
        idx = pd.DatetimeIndex(bars.index).tz_localize(None).normalize()
        exit_col = COLUMNS["exit_long"]
        cols: dict[str, Any] = {
            "open": bars["open"].to_numpy(float),
            "high": bars["high"].to_numpy(float),
            "low": bars["low"].to_numpy(float),
            "close": bars["close"].to_numpy(float),
            "turnover": (bars["close"] * bars["volume"]).to_numpy(float),
            "score": (bars["close"].pct_change(mom_len) * 100.0).to_numpy(float),
            "entry": prepared[COLUMNS["entry_long"]].fillna(False).to_numpy(bool),
            "exit": (
                prepared[exit_col].fillna(False).to_numpy(bool)
                if exit_col in prepared
                else np.zeros(len(bars), bool)
            ),
        }
        for key, col in VALUES.items():
            if col in prepared:
                cols[key] = prepared[col].to_numpy(float)
        for n in plan.atr_lengths:
            atr = registry.indicators.create("atr", {"length": n}).compute(bars)
            cols[f"atr{n}"] = atr.to_numpy(float)  # positional: the frame index is tz-naive
        for key, arr in gap_columns(strategy, bars, idx).items():
            cols[key] = arr
        f = pd.DataFrame(cols, index=idx)
        frames[sym] = f[~f.index.duplicated(keep="last")]
    if not frames:
        raise ServiceError("No NIFTY 500 stock has stored daily data", 422)
    names = sorted(frames)
    cal = pd.DatetimeIndex(sorted(set().union(*(f.index for f in frames.values()))))

    def wide(col: str, fill: Any) -> np.ndarray:
        return np.column_stack([frames[s][col].reindex(cal, fill_value=fill) for s in names])

    index = _nifty_series(ctx)
    if index is None:  # fall back to the NIFTY 50 ETF in the store
        info = ctx.store.series_info(f"NSE:{BENCHMARK}", D1.base)
        bars = None if info is None else ctx.loader.load(info.instrument, D1, None, None)
        if bars is None or bars.empty:
            raise ServiceError("No NIFTY 50 index data (vendor Yahoo file or NIFTYBEES)", 422)
        index = pd.Series(
            bars["close"].to_numpy(float), index=pd.DatetimeIndex(bars.index).tz_localize(None)
        ).sort_index()
    nifty = index.reindex(index.index.union(cal)).ffill().reindex(cal).to_numpy(float)
    return etf.Panel(
        dates=cal,
        symbols=names,
        open=wide("open", np.nan).astype(float),
        high=wide("high", np.nan).astype(float),
        close=wide("close", np.nan).astype(float),
        turnover=wide("turnover", np.nan).astype(float),
        entry=wide("entry", False).astype(bool),
        nifty_close=nifty,
        classes={s: sectors.get(s, "Unclassified") for s in names},
        kinds={},
        missing=missing,
        equity_flags=[True] * len(names),
        plan=plan,
        low=wide("low", np.nan).astype(float),
        score=wide("score", np.nan).astype(float),
        exit_signal=wide("exit", False).astype(bool),
        atr={n: wide(f"atr{n}", np.nan).astype(float) for n in plan.atr_lengths},
        limit=wide("entry_limit", np.nan).astype(float)
        if "entry_limit" in strategy.values
        else None,
        limit_bars=strategy.limit_bars,
        stop_level=(
            wide("stop_level", np.nan).astype(float) if "stop_level" in strategy.values else None
        ),
        gap={k: wide(f"gap_{k}", np.nan).astype(float) for k in GAP_KEYS}
        if fvg_call(strategy)
        else None,
    )


def _rows(ctx: Any) -> list[dict[str, Any]]:
    rows, _ = resolve_items(ctx, UniverseSelector(name=UNIVERSE))
    return rows


def by_sector(trades: list[dict[str, Any]], stocks: dict[str, int]) -> list[dict[str, Any]]:
    """One row per sector from the ledger: the fund's result and the signals' own win rate."""
    out = []
    for sector in sorted({t["asset_class"] for t in trades} | set(stocks)):
        rs = [t for t in trades if t["asset_class"] == sector and t["status"] != "PENDING"]
        taken = [t for t in rs if t["taken"]]
        closed = [t for t in taken if t["status"] in ("WIN", "LOSS")]
        replay = [t for t in rs if t["entry_date"] is not None]  # taken or missed with a buy price
        done = [t for t in replay if t["exit_date"] is not None]  # the strategy's exit was reached
        won = [t for t in done if (t["pnl_pct"] or 0) > 0]
        days = [t["days_held"] for t in done if t["days_held"] is not None]
        out.append(
            {
                "sector": sector,
                "stocks": stocks.get(sector, 0),
                "signals": len(rs),
                "taken": len(taken),
                "missed": len(rs) - len(taken),
                "closed": len(closed),
                "wins": sum(1 for t in closed if t["status"] == "WIN"),
                "income": round(sum(t["pnl"] for t in closed), 2),
                "avg_pnl_pct": round(float(np.mean([t["pnl_pct"] for t in closed])), 2)
                if closed
                else None,
                "signal_win_rate_pct": round(len(won) / len(done) * 100, 1) if done else None,
                "median_signal_pnl_pct": round(
                    float(np.median([t["pnl_pct"] for t in replay if t["pnl_pct"] is not None])), 2
                )
                if replay
                else None,
                "median_days_held": float(np.median(days)) if days else None,
            }
        )
    return sorted(out, key=lambda r: -(r["signal_win_rate_pct"] or -1))


def trim_missed(trades: list[dict[str, Any]], keep: int) -> list[dict[str, Any]]:
    """Every taken / open / pending trade, plus only the ``keep`` most recent missed signals.

    ``trades`` is oldest first. Missed signals are by far the most rows (and bytes) of a run, so
    the ledger lists the latest ones; counts and the sector table still use all of them.
    """
    n_missed = sum(1 for t in trades if t["status"] == "MISSED")
    skip = max(0, n_missed - keep)  # oldest missed rows to drop
    out = []
    for t in trades:
        if t["status"] == "MISSED" and skip > 0:
            skip -= 1
            continue
        out.append(t)
    return out


def run_stock_trend_plan(req: StockTrendPlanRequest) -> dict[str, Any]:
    ctx = get_ctx()
    rows = _rows(ctx)
    if not rows:
        raise ServiceError("The NIFTY 500 universe has no symbols", 422)
    panel = _panel(
        tuple(sorted(r["symbol"] for r in rows)),
        req.strategy,
        params_key(req.strategy_params),
        filters_key(req),
        panel_key(req.exit_rules, own_exit_default=True),
    )
    own = build_strategy(req.strategy, req.strategy_params)
    panel = overlay(panel, req, target_pct=None, strategy_has_exit="exit_long" in own.conditions)
    chosen = None if req.symbols is None else {x.strip().upper() for x in req.symbols}
    wanted = None if req.sectors is None else set(req.sectors)
    allowed = [
        i
        for i, s in enumerate(panel.symbols)
        if (chosen is None or s in chosen) and (wanted is None or panel.classes[s] in wanted)
    ]
    if not allowed:
        raise ServiceError("No stocks selected", 422)
    first, last = window(req)
    start, end = day_start(first), day_start(last)
    dates = panel.dates
    s = 0 if start is None else int(dates.searchsorted(start.replace(tzinfo=None)))
    e = len(dates) if end is None else int(dates.searchsorted(end.replace(tzinfo=None), "right"))
    if e - s < 2:
        raise ServiceError("Fewer than two sessions of data in the chosen dates", 422)
    charges = StockCharges(_schedule(ctx) if req.costs else None)
    # Signals need the close of the signal day at or above ``min_price`` (sub-rupee prices in
    # old, badly adjusted series turn into thousands of percent).
    panel = replace(panel, entry=panel.entry & (np.nan_to_num(panel.close) >= req.min_price))
    if req.rank_by == "turnover":
        panel = replace(panel, score=None)
    res = etf.simulate(panel, _as_etf_request(req), allowed, charges, s, e)
    for t in res["trades"]:
        t["reason"] = t["reason"].replace("this ETF", "this stock").replace("ETF did", "Stock did")
    summary = res["summary"]
    summary["missed_by_reason"] = {
        k.replace("this ETF", "this stock").replace("ETF did", "Stock did"): v
        for k, v in summary["missed_by_reason"].items()
    }
    counts: dict[str, int] = {}
    for i in allowed:
        sec = panel.classes[panel.symbols[i]]
        counts[sec] = counts.get(sec, 0) + 1
    attach_gaps(res["trades"], panel)
    gaps = {(t["symbol"], t["signal_date"]): t.get("gap") for t in res["trades"]}
    for sym_row in res.get("by_symbol", []):  # the same gap on each signal of the Trade stats
        for sig in sym_row["signal_list"]:
            sig["gap"] = gaps.get((sym_row["symbol"], sig["signal_date"]))
    sectors_table = by_sector(res["trades"], counts)
    missed_total = sum(1 for t in res["trades"] if t["status"] == "MISSED")
    res["trades"] = trim_missed(res["trades"], req.max_missed)
    return clean(
        {
            "request": json.loads(req.model_dump_json()),
            "strategy": req.strategy,
            "stocks": len(allowed),
            "slots": etf.slot_count(req.position_pct),
            "excluded": len(panel.symbols) - len(allowed),
            "missing": panel.missing,
            "exits": list(panel.plan.labels) if panel.plan else [],
            "has_stop": bool(panel.plan and panel.plan.has_stop),
            "by_sector": sectors_table,
            "missed_total": missed_total,
            "missed_listed": min(missed_total, req.max_missed),
            **res,
        }
    )


def _as_etf_request(req: StockTrendPlanRequest) -> etf.TrendPlanRequest:
    return etf.TrendPlanRequest(
        capital=req.capital,
        position_pct=req.position_pct,
        nifty_filter=req.nifty_filter,
        nifty_sma=req.nifty_sma,
        costs=req.costs,
    )


def stock_options() -> dict[str, Any]:
    """Strategies the page can apply and the years the stored stock data covers."""
    ctx = get_ctx()
    keys = [f"NSE:{r['symbol']}" for r in _rows(ctx)]
    return options(ctx, keys, STOCK_DEFAULT_STRATEGY)


def list_stocks() -> list[dict[str, Any]]:
    """Every NIFTY 500 stock with its sector, industry and the indices it belongs to."""
    ctx = get_ctx()
    sm = sector_map(ctx)
    held: dict[str, list[str]] = {}
    for defn in INDICES:
        found = sm.members(defn.name)
        for sym in found.symbols if found else []:
            held.setdefault(sym.upper(), []).append(defn.name)
    return [
        {
            "symbol": r["symbol"],
            "sector": r["sector"] or "Unclassified",
            "industry": r["industry"],
            "indices": held.get(r["symbol"], []),
        }
        for r in _rows(ctx)
    ]
