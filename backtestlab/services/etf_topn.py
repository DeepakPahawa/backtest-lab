"""ETF Top-N: trade a rule strategy only on the day's N most-traded ETFs, from one fund.

Each session, after the close, the ETFs are ranked by **traded value** (``close x volume``, or its
average over ``rank_days`` sessions). An ETF's buy signal counts only if it ranks in the top N that
day. Several Top-N "categories" (10 / 20 / 30 / 40 / 50 by default) are simulated side by side on
the same signals, each from its own ``capital``.

Rules of one simulation:

* **Signals** come from the strategy's ``entry_long`` / ``exit_long`` rules on daily bars (for
  ``etf_ema_rsi_trend``: buy when EMA 9 crosses above EMA 26 with RSI(14) > 50, sell when EMA 9
  crosses back below EMA 26). Both are known at a session's close and **fill at the ETF's next
  open**, so nothing uses information from the future.
* **Slots**: at most N positions at once. A new position gets ``fund value / N`` (the fund marked
  at the previous close, so it compounds), capped at the free cash, in whole units. When more
  ETFs signal than there are free slots, the most-traded ones are taken first; the rest are
  counted as skipped.
* **Exits** happen on the strategy's exit signal whether or not the ETF is still in the top N.
  Positions still open on the last bar are marked at that close (status ``OPEN``).
* **Charges** (``costs=True``): Zerodha delivery charges from the dated rates file (no brokerage,
  exchange transaction charge, SEBI fee, stamp duty on buys, DP charge on sells, GST), with ETF
  STT: nil on the buy, 0.001% on the sale of equity ETFs, nil for gold / silver / debt ETFs.
  No slippage beyond filling at the open.

A closed trade is a **WIN** when its profit after charges is above zero, else a **LOSS**.
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backtestlab.core import registry
from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.costs.zerodha import ChargeSchedule, load_schedule
from backtestlab.sdk.rules import COLUMNS, RuleStrategy
from backtestlab.services.common import ServiceError, clean, day_start, get_ctx
from backtestlab.services.universes import UniverseSelector, resolve_symbols

D1 = Timeframe.D1
ETF_STT_SELL_PCT = 0.001  # STT on selling units of an equity-oriented fund on the exchange
PENDING_BUY_SESSIONS = 5  # a buy order waits this many sessions for the ETF to trade, then lapses
BENCHMARK = "NIFTYBEES"


class EtfTopNRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: str = "etf_ema_rsi_trend"
    params: dict[str, Any] = Field(default_factory=dict)
    universe: UniverseSelector = Field(default_factory=lambda: UniverseSelector(name="ETF"))
    tops: list[int] = Field(default_factory=lambda: [10, 20, 30, 40, 50])
    capital: float = Field(default=1_000_000.0, gt=0)
    start: date | None = None
    end: date | None = None
    rank_days: int = Field(
        default=1, ge=1, le=60, description="Rank by traded value averaged over this many days."
    )
    asset_classes: list[str] | None = Field(
        default=None,
        description="Keep only these ETF classes (EQUITY, COMMODITY, DEBT, GLOBAL INDICES, "
        "HYBRID) from DATA_DIR/universes/ETF_meta.csv; default all.",
    )
    costs: bool = True
    trades: bool = True

    @field_validator("tops")
    @classmethod
    def _tops(cls, v: list[int]) -> list[int]:
        if not v or any(n < 1 for n in v):
            raise ValueError("tops must be positive numbers of ETFs")
        return sorted(set(v))


# --------------------------------------------------------------------------- data


@dataclass
class Panel:
    """Daily bars and signals of every ETF on one shared calendar (NaN / False where no bar)."""

    dates: pd.DatetimeIndex
    symbols: list[str]
    open: np.ndarray  # (days, symbols)
    close: np.ndarray
    turnover: np.ndarray  # close x volume
    entry: np.ndarray  # bool
    exit: np.ndarray  # bool
    classes: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)


def _etf_classes(ctx: Any) -> dict[str, str]:
    """``symbol -> asset class`` from NSE's ETF list (saved next to the ETF universe)."""
    path = ctx.settings.data_dir / "universes" / "ETF_meta.csv"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig") as fh:
        return {
            r["Symbol"].strip().upper(): (r.get("ETF Underlying") or "").strip().upper()
            for r in csv.DictReader(fh)
        }


@lru_cache(maxsize=2)
def _panel(strategy_name: str, params_json: str, symbols: tuple[str, ...], exch: str) -> Panel:
    ctx = get_ctx()
    try:
        strategy = registry.strategies.create(strategy_name, json.loads(params_json))
    except registry.UnknownPluginError as exc:
        raise ServiceError(str(exc), 404) from exc
    if not isinstance(strategy, RuleStrategy) or "entry_long" not in strategy.conditions:
        raise ServiceError(f"{strategy_name} has no entry_long rule to simulate", 422)
    if "exit_long" not in strategy.conditions:
        raise ServiceError(f"{strategy_name} has no exit_long rule (needed to close trades)", 422)
    primary = strategy.primary_timeframe() or D1
    frames: dict[str, pd.DataFrame] = {}
    missing: list[str] = []
    for sym in symbols:
        info = ctx.store.series_info(f"{exch}:{sym}", primary.base)
        bars = None if info is None else ctx.loader.load(info.instrument, primary, None, None)
        if bars is None or bars.empty:
            missing.append(sym)
            continue
        prepared = strategy.prepare_frames(FrameSet(primary, {primary: bars}))
        idx = pd.DatetimeIndex(bars.index).tz_localize(None).normalize()
        frames[sym] = pd.DataFrame(
            {
                "open": bars["open"].to_numpy(float),
                "close": bars["close"].to_numpy(float),
                "turnover": (bars["close"] * bars["volume"]).to_numpy(float),
                "entry": prepared[COLUMNS["entry_long"]].fillna(False).to_numpy(bool),
                "exit": prepared[COLUMNS["exit_long"]].fillna(False).to_numpy(bool),
            },
            index=idx,
        )
        frames[sym] = frames[sym][~frames[sym].index.duplicated(keep="last")]
    if not frames:
        raise ServiceError(
            f"None of the {len(symbols)} ETFs has stored daily data. "
            "Fetch it with: backtestlab data fetch --universe ETF --interval day",
            422,
        )
    names = sorted(frames)
    cal = pd.DatetimeIndex(sorted(set().union(*(f.index for f in frames.values()))))

    def wide(col: str, fill: Any) -> np.ndarray:
        return np.column_stack([frames[s][col].reindex(cal, fill_value=fill) for s in names])

    return Panel(
        dates=cal,
        symbols=names,
        open=wide("open", np.nan).astype(float),
        close=wide("close", np.nan).astype(float),
        turnover=wide("turnover", np.nan).astype(float),
        entry=wide("entry", False).astype(bool),
        exit=wide("exit", False).astype(bool),
        classes=_etf_classes(ctx),
        missing=missing,
    )


# --------------------------------------------------------------------------- charges


class Charges:
    """Zerodha delivery charges on one ETF fill (see the module docstring for the STT rule)."""

    def __init__(self, schedule: ChargeSchedule | None) -> None:
        self.schedule = schedule

    def __call__(self, value: float, *, buy: bool, on: date, equity_etf: bool) -> float:
        if self.schedule is None or value <= 0:
            return 0.0
        s = self.schedule
        p = s.profile("eq_delivery", on)
        r = s.round_to
        if p.brokerage_flat is not None:
            brokerage = p.brokerage_flat
        else:
            brokerage = value * p.brokerage_pct / 100.0
            if p.brokerage_max is not None:
                brokerage = min(brokerage, p.brokerage_max)
        txn = round(value * p.txn_pct["NSE"] / 100.0, r) if p.txn_pct else 0.0
        sebi = round(value * p.sebi_per_crore / 1e7, r)
        dp = 0.0 if buy else p.dp_per_sell
        brokerage = round(brokerage, r)
        gst = round((brokerage + txn + sebi + dp) * s.gst_pct / 100.0, r)
        stamp = round(value * p.stamp_buy_pct / 100.0, r) if buy else 0.0
        stt = 0.0 if buy or not equity_etf else round(value * ETF_STT_SELL_PCT / 100.0, r)
        return brokerage + txn + sebi + dp + gst + stamp + stt


# --------------------------------------------------------------------------- simulation


def _ranks(turnover: np.ndarray, rank_days: int) -> np.ndarray:
    """Rank (1 = most traded) of each ETF on each day; ``inf`` when it did not trade."""
    tv = turnover
    if rank_days > 1:
        tv = (
            pd.DataFrame(turnover)
            .rolling(rank_days, min_periods=1)
            .mean()
            .where(~np.isnan(turnover))
            .to_numpy()
        )
    key = np.where(np.isnan(tv), -np.inf, tv)
    order = np.argsort(-key, axis=1, kind="stable")
    ranks = np.empty_like(order, dtype=float)
    rows = np.arange(key.shape[0])[:, None]
    ranks[rows, order] = np.arange(1, key.shape[1] + 1)
    ranks[np.isnan(tv)] = np.inf
    return ranks


def simulate(  # noqa: PLR0912, PLR0915
    panel: Panel,
    top_n: int,
    capital: float,
    charges: Charges,
    *,
    ranks: np.ndarray,
    start_idx: int = 0,
    end_idx: int | None = None,
) -> dict[str, Any]:
    """One Top-N category from ``capital``; days ``start_idx .. end_idx`` of the panel."""
    end_idx = len(panel.dates) if end_idx is None else end_idx
    syms = panel.symbols
    equity_etf = [panel.classes.get(s, "EQUITY") == "EQUITY" for s in syms]
    cash = capital
    held: dict[int, dict[str, Any]] = {}
    pending_buy: list[dict[str, Any]] = []
    pending_sell: set[int] = set()
    last_close = np.full(len(syms), np.nan)
    trades: list[dict[str, Any]] = []
    skipped_slots = skipped_cash = signals = 0
    total_charges = 0.0
    curve: list[tuple[pd.Timestamp, float, float, int]] = []
    prev_equity = capital

    for k in range(start_idx, end_idx):
        day = panel.dates[k]
        today = day.date()
        o, c = panel.open[k], panel.close[k]

        # 1. the open: yesterday's sell orders, then buy orders
        for j in sorted(pending_sell):
            if math.isnan(o[j]):
                continue  # did not trade today: sell at its next open
            pos = held.pop(j)
            pending_sell.discard(j)
            value = pos["units"] * o[j]
            fee = charges(value, buy=False, on=today, equity_etf=equity_etf[j])
            cash += value - fee
            total_charges += fee
            pos.update(exit_date=day, exit_price=float(o[j]), exit_value=value, sell_charges=fee)
            trades.append(pos)
        waiting = []
        for order in pending_buy:
            j = order["j"]
            if math.isnan(o[j]):
                order["waited"] += 1
                if order["waited"] < PENDING_BUY_SESSIONS:
                    waiting.append(order)
                else:
                    skipped_cash += 1  # never traded again in time
                continue
            price = float(o[j])
            budget = min(prev_equity / top_n, cash)
            # headroom so the buy plus its charges fits the budget
            fee_rate = 0.0005 if charges.schedule is not None else 0.0
            units = math.floor(budget / (price * (1 + fee_rate)))
            if units < 1:
                skipped_cash += 1
                continue
            value = units * price
            fee = charges(value, buy=True, on=today, equity_etf=equity_etf[j])
            if value + fee > cash:
                units -= 1
                value = units * price
                fee = charges(value, buy=True, on=today, equity_etf=equity_etf[j])
                if units < 1:
                    skipped_cash += 1
                    continue
            cash -= value + fee
            total_charges += fee
            held[j] = {
                "symbol": syms[j],
                "signal_date": order["signal_date"],
                "rank": order["rank"],
                "traded_value": order["traded_value"],
                "entry_date": day,
                "entry_price": price,
                "units": units,
                "invested": value,
                "buy_charges": fee,
            }
        pending_buy = waiting

        # 2. the close: value the fund
        has = ~np.isnan(c)
        last_close[has] = c[has]
        held_value = sum(p["units"] * last_close[j] for j, p in held.items())
        equity = cash + held_value
        curve.append((day, equity, cash, len(held)))
        prev_equity = equity

        # 3. signals at the close, filled at the next open
        for j, pos in held.items():
            if j not in pending_sell and panel.exit[k, j]:
                pending_sell.add(j)
                pos["exit_signal_date"] = day
        rk = ranks[k]
        busy = {o_["j"] for o_ in pending_buy}
        cands = [
            j
            for j in np.flatnonzero(panel.entry[k] & (rk <= top_n))
            if j not in held and j not in busy
        ]
        signals += len(cands)
        free = top_n - (len(held) - len(pending_sell)) - len(pending_buy)
        for cand in sorted(cands, key=lambda c: rk[c]):
            if free <= 0:
                skipped_slots += 1
                continue
            free -= 1
            pending_buy.append(
                {
                    "j": int(cand),
                    "signal_date": day,
                    "rank": int(rk[cand]),
                    "traded_value": float(panel.turnover[k, cand]),
                    "waited": 0,
                }
            )

    last_day = panel.dates[end_idx - 1]
    for j, pos in held.items():  # still open: marked at the last close
        pos.update(
            exit_date=None,
            exit_price=float(last_close[j]),
            exit_value=pos["units"] * float(last_close[j]),
            sell_charges=0.0,
            open=True,
        )
        trades.append(pos)
    return _report(
        trades,
        curve,
        panel,
        capital=capital,
        top_n=top_n,
        last_day=last_day,
        signals=signals,
        skipped_slots=skipped_slots,
        skipped_cash=skipped_cash,
        total_charges=total_charges,
    )


def _session_gap(panel: Panel, a: pd.Timestamp, b: pd.Timestamp) -> int:
    """Sessions from ``a`` to ``b`` on the panel's calendar."""
    return int(panel.dates.searchsorted(b)) - int(panel.dates.searchsorted(a))


def _report(
    trades: list[dict[str, Any]],
    curve: list[tuple[pd.Timestamp, float, float, int]],
    panel: Panel,
    *,
    capital: float,
    top_n: int,
    last_day: pd.Timestamp,
    signals: int,
    skipped_slots: int,
    skipped_cash: int,
    total_charges: float,
) -> dict[str, Any]:
    rows = []
    for t in sorted(trades, key=lambda t: (t["entry_date"], t["symbol"])):
        cost = t["invested"] + t["buy_charges"]
        pnl = t["exit_value"] - t["sell_charges"] - cost
        is_open = t.get("open", False)
        rows.append(
            {
                "symbol": t["symbol"],
                "asset_class": panel.classes.get(t["symbol"], ""),
                "signal_date": t["signal_date"].date().isoformat(),
                "rank": t["rank"],
                "traded_value_cr": round(t["traded_value"] / 1e7, 2),
                "entry_date": t["entry_date"].date().isoformat(),
                "entry_price": round(t["entry_price"], 2),
                "units": t["units"],
                "invested": round(t["invested"], 2),
                "exit_signal_date": (
                    t["exit_signal_date"].date().isoformat() if t.get("exit_signal_date") else None
                ),
                "exit_date": None if is_open else t["exit_date"].date().isoformat(),
                "exit_price": round(t["exit_price"], 2),
                "exit_value": round(t["exit_value"], 2),
                "charges": round(t["buy_charges"] + t["sell_charges"], 2),
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl / cost * 100, 2) if cost else None,
                "days_held": _session_gap(panel, t["entry_date"], t["exit_date"] or last_day),
                "status": "OPEN" if is_open else ("WIN" if pnl > 0 else "LOSS"),
            }
        )
    closed = [r for r in rows if r["status"] != "OPEN"]
    wins = [r for r in closed if r["status"] == "WIN"]
    losses = [r for r in closed if r["status"] == "LOSS"]

    eq = pd.DataFrame(curve, columns=["date", "equity", "cash", "positions"]).set_index("date")
    values = eq["equity"].to_numpy()
    peak = np.maximum.accumulate(values)
    dd = (values - peak) / peak
    final = float(values[-1])
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1 / 365.25)
    cagr = ((final / capital) ** (1 / years) - 1) * 100 if final > 0 else None
    gross_win = sum(r["pnl"] for r in wins)
    gross_loss = -sum(r["pnl"] for r in losses)

    yearly = []
    start_value = capital
    eq.index = pd.DatetimeIndex(eq.index)
    for year, grp in eq.groupby(pd.DatetimeIndex(eq.index).year):
        end_value = float(grp["equity"].iloc[-1])
        yc = [r for r in closed if int(r["exit_date"][:4]) == year]
        yw = sum(1 for r in yc if r["status"] == "WIN")
        yearly.append(
            {
                "year": int(str(year)),
                "start_value": round(start_value, 2),
                "end_value": round(end_value, 2),
                "return_pct": round((end_value / start_value - 1) * 100, 2),
                "growth_x": round(end_value / capital, 3),
                "trades": len(yc),
                "wins": yw,
                "losses": len(yc) - yw,
                "profit": round(sum(r["pnl"] for r in yc), 2),
                "max_drawdown_pct": round(
                    float(((grp["equity"] - grp["equity"].cummax()) / grp["equity"].cummax()).min())
                    * 100,
                    2,
                ),
            }
        )
        start_value = end_value

    by_symbol: dict[str, dict[str, Any]] = {}
    for r in closed:
        e = by_symbol.setdefault(
            r["symbol"], {"symbol": r["symbol"], "trades": 0, "wins": 0, "profit": 0.0}
        )
        e["trades"] += 1
        e["wins"] += r["status"] == "WIN"
        e["profit"] += r["pnl"]

    return {
        "top_n": top_n,
        "summary": {
            "final_value": round(final, 2),
            "total_return_pct": round((final / capital - 1) * 100, 2),
            "cagr_pct": None if cagr is None else round(cagr, 2),
            "max_drawdown_pct": round(float(dd.min()) * 100, 2),
            "trades": len(rows),
            "closed": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "open": len(rows) - len(closed),
            "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else None,
            "avg_win_pct": round(float(np.mean([r["pnl_pct"] for r in wins])), 2) if wins else None,
            "avg_loss_pct": (
                round(float(np.mean([r["pnl_pct"] for r in losses])), 2) if losses else None
            ),
            "best_trade": max(closed, key=lambda r: r["pnl"])["pnl"] if closed else None,
            "worst_trade": min(closed, key=lambda r: r["pnl"])["pnl"] if closed else None,
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
            "avg_days_held": (
                round(float(np.mean([r["days_held"] for r in closed])), 1) if closed else None
            ),
            "signals": signals,
            "skipped_no_slot": skipped_slots,
            "skipped_no_cash": skipped_cash,
            "charges": round(total_charges, 2),
            "avg_invested_pct": round(float((1 - eq["cash"] / eq["equity"]).mean() * 100), 1),
            "first_day": eq.index[0].date().isoformat(),
            "last_day": last_day.date().isoformat(),
        },
        "yearly": yearly,
        "equity": [
            {"date": d.date().isoformat(), "value": round(float(v), 2)}
            for d, v in zip(pd.DatetimeIndex(eq.index), eq["equity"], strict=True)
        ],
        "by_symbol": sorted(
            ({**v, "profit": round(v["profit"], 2)} for v in by_symbol.values()),
            key=lambda v: -v["profit"],
        ),
        "trades": rows,
    }


def _benchmark(panel: Panel, capital: float, s: int, e: int) -> dict[str, Any] | None:
    """``capital`` in NIFTYBEES at the first open, held (no charges): the market to beat."""
    if BENCHMARK not in panel.symbols:
        return None
    j = panel.symbols.index(BENCHMARK)
    closes = pd.Series(panel.close[s:e, j], index=panel.dates[s:e]).ffill()
    opens = panel.open[s:e, j]
    first = int(np.flatnonzero(~np.isnan(opens))[0])
    units = capital / opens[first]
    value = (closes * units).fillna(capital)
    value.iloc[:first] = capital
    yearly = []
    start_value = capital
    for year, grp in value.groupby(value.index.year):
        end_value = float(grp.iloc[-1])
        yearly.append(
            {
                "year": int(year),
                "end_value": round(end_value, 2),
                "return_pct": round((end_value / start_value - 1) * 100, 2),
            }
        )
        start_value = end_value
    final = float(value.iloc[-1])
    years = max((value.index[-1] - value.index[0]).days / 365.25, 1 / 365.25)
    return {
        "symbol": BENCHMARK,
        "final_value": round(final, 2),
        "total_return_pct": round((final / capital - 1) * 100, 2),
        "cagr_pct": round(((final / capital) ** (1 / years) - 1) * 100, 2),
        "yearly": yearly,
        "equity": [
            {"date": d.date().isoformat(), "value": round(float(v), 2)} for d, v in value.items()
        ],
    }


def run_etf_topn(req: EtfTopNRequest) -> dict[str, Any]:
    ctx = get_ctx()
    symbols = resolve_symbols(ctx, req.universe)
    if not symbols:
        raise ServiceError("The selected universe has no symbols", 422)
    if req.asset_classes:
        keep = {c.strip().upper() for c in req.asset_classes}
        classes = _etf_classes(ctx)
        symbols = [s for s in symbols if classes.get(s, "") in keep]
        if not symbols:
            raise ServiceError(f"No ETFs of class {sorted(keep)} in the universe", 422)
    panel = _panel(
        req.strategy,
        json.dumps(req.params, sort_keys=True),
        tuple(sorted(symbols)),
        req.universe.exchange.value,
    )
    start, end = day_start(req.start), day_start(req.end)
    dates = panel.dates
    s = 0 if start is None else int(dates.searchsorted(start.replace(tzinfo=None)))
    e = len(dates) if end is None else int(dates.searchsorted(end.replace(tzinfo=None), "right"))
    if e - s < 2:
        raise ServiceError("Fewer than two sessions of data in the chosen dates", 422)
    ranks = _ranks(panel.turnover, req.rank_days)
    charges = Charges(_schedule(ctx) if req.costs else None)
    results = []
    for n in req.tops:
        res = simulate(panel, n, req.capital, charges, ranks=ranks, start_idx=s, end_idx=e)
        if not req.trades:
            res["trades"] = []
        results.append(res)
    return clean(
        {
            "strategy": req.strategy,
            "params": req.params,
            "capital": req.capital,
            "rank_days": req.rank_days,
            "costs": req.costs,
            "etfs": len(panel.symbols),
            "missing": panel.missing,
            "first_day": dates[s].date().isoformat(),
            "last_day": dates[e - 1].date().isoformat(),
            "results": results,
            "benchmark": _benchmark(panel, req.capital, s, e),
        }
    )


def _schedule(ctx: Any) -> ChargeSchedule:
    override = ctx.settings.data_dir / "zerodha_charges.yaml"
    return load_schedule(override if override.exists() else None)
