"""ETF Trend Plan: one fund trades the EMA 9/26 + RSI + Nifty-SMA signal across every ETF.

Rules of the simulation:

* **Signal** (known at a session's close): EMA 9 crosses above EMA 26, RSI(14) is above
  ``rsi_min`` and the Nifty (NIFTYBEES close) is above its ``nifty_sma``-day simple moving
  average that same day. The order **fills at the next session's open**.
* **Slots**: the fund is split into ``100 / position_pct`` parts (100% -> 1, 50% -> 2, 33.33% -> 3,
  25% -> 4, 20% -> 5, 10% -> 10, 5% -> 20) and that many trades may be open at once. A signal that
  finds every slot taken is MISSED; a slot is free again once its trade is closed.
* **Pool**: every row shows the fund value (cash + holdings at their last close). A taken trade:
  before the buy (the sizing base) and at the close of the day it was sold; if still open, the
  latest fund value. A missed signal: the fund value when it was turned down, same before and
  after because nothing changed.
* **Size**: each trade is ``position_pct`` % of the fund value at the previous close, in whole
  units. If free cash covers less than 90% of that amount (or buys under one unit) the signal is
  **MISSED** (red in the app). A signal on an ETF already held is MISSED too. Competing signals
  on one day are served most-traded-first (close x volume of the signal day).
* **Exit**: a +``target_pct`` % limit sell, no stop. Checked from the session after the buy: a gap
  open above the target fills at the open, else a high at or above the target fills at the target
  price. The cash of an intraday target hit is usable from the next session. Open positions on
  the last bar are marked at that close (``OPEN``).
* **Charges** (``costs=True``): the same Zerodha delivery charges as ``etf_topn``.
* The reported period (CAGR, monthly and yearly tables, charts) starts on the signal date of the
  first trade taken; the idle warm-up before it (indicators need history) is not counted.
* Missed signals carry a hypothetical outcome (would the target have been hit, and when).
* Income per month / year is the net profit of trades closed in that period; the equity change
  (including open positions marked to market) is reported beside it.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import numpy as np
import pandas as pd
from pydantic import ConfigDict, Field

from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.rules import COLUMNS
from backtestlab.services.common import ServiceError, clean, day_start, get_ctx
from backtestlab.services.etf_topn import BENCHMARK, Charges, _etf_classes, _schedule
from backtestlab.services.fvg_gap import GAP_KEYS, attach_gaps, fvg_call, gap_columns
from backtestlab.services.trend_exit_choice import overlay, panel_key
from backtestlab.services.trend_exits import ExitPlan, Tracker, walk
from backtestlab.services.trend_options import (
    DEFAULT_STRATEGY,
    DEFAULT_TARGET_PCT,
    StrategyChoice,
    build_strategy,
    filters_key,
    options,
    params_key,
    parse_filters_key,
    resolve_target,
    window,
)
from backtestlab.services.universes import UniverseSelector, resolve_symbols

D1 = Timeframe.D1
STRATEGY = DEFAULT_STRATEGY
PENDING_BUY_SESSIONS = 5
MIN_FILL = 0.9  # a buy must be able to use this share of its intended amount, else it is missed
FEE_HEADROOM = 0.0005


# The user's own ETF list: a one-click preset on the pages.
MY_ETFS = frozenset(
    [
        "ALPHAETF",
        "AUTOBEES",
        "BANKBEES",
        "BNKETFAXIS",
        "COMMOIETF",
        "CONSUMBEES",
        "CPSEETF",
        "DIVOPPBEES",
        "FMCGIETF",
        "GOLDBEES",
        "HDFCBSE500",
        "HDFCSML250",
        "HEALTHY",
        "INFRABEES",
        "ITBEES",
        "JUNIORBEES",
        "MAFANG",
        "MAKEINDIA",
        "METALIETF",
        "MID150BEES",
        "MODEFENCE",
        "MOLOWVOL",
        "MOMOMENTUM",
        "MONIFTY500",
        "NIFTYBEES",
        "NIFTYQLITY",
        "NV20BEES",
        "PHARMABEES",
        "PSUBNKBEES",
        "PVTBANIETF",
        "QUAL30IETF",
        "SBIGOLD",
        "SENSEXIETF",
        "SILVERBEES",
    ]
)


class TrendPlanRequest(StrategyChoice):
    model_config = ConfigDict(extra="forbid")

    capital: float = Field(default=1_000_000.0, gt=0)
    position_pct: float = Field(default=100.0, gt=0, le=100, description="% of fund per trade")
    target_pct: float | None = Field(
        default=None,
        gt=0,
        le=50,
        description="Sell at +this %. Blank: the strategy's own target_pct param (default 5).",
    )
    symbols: list[str] | None = Field(
        default=None, description="ETFs to trade (default: every ETF in the universe)."
    )
    nifty_filter: bool = True
    nifty_sma: int = Field(default=50, ge=2, le=400)
    costs: bool = True


@dataclass
class Panel:
    dates: pd.DatetimeIndex
    symbols: list[str]
    open: np.ndarray
    high: np.ndarray
    close: np.ndarray
    turnover: np.ndarray
    entry: np.ndarray
    nifty_close: np.ndarray
    classes: dict[str, str]
    kinds: dict[str, str]  # symbol -> GOLD / SILVER / ""
    missing: list[str]
    equity_flags: list[bool] | None = None  # per symbol: pays STT on a sell; default from classes
    # Strategy exits (Stock Trend Plan): when ``plan`` is set the strategy's own stop / trail /
    # target / rule / time exits replace the fixed +target % sell.
    plan: ExitPlan | None = None
    low: np.ndarray | None = None
    exit_signal: np.ndarray | None = None
    atr: dict[int, np.ndarray] = field(default_factory=dict)
    # Optional ranking score (days, symbols): when set, same-day buy orders are filled highest
    # score first instead of most traded first. Known at the signal close, so no lookahead.
    score: np.ndarray | None = None
    # Limit entries (``entry_limit``): the buy price per signal (days, symbols), working
    # ``limit_bars`` sessions; and ``stop_loss: {level}`` stops per signal. Read at the signal
    # close, so no lookahead.
    limit: np.ndarray | None = None
    limit_bars: int = 1
    stop_level: np.ndarray | None = None
    # FVG strategies: per signal (days, symbols), the bullish gap the buy is a retest of, as
    # epoch-day numbers of its three candles ``c1`` / ``c2`` / ``c3`` and its ``top`` / ``bottom``
    # price. Display only: it never feeds a decision.
    gap: dict[str, np.ndarray] | None = None


def _kind(symbol: str, text: str) -> str:
    t = f"{symbol} {text}".upper()
    if "SILV" in t:
        return "SILVER"
    if "GOLD" in t:
        return "GOLD"
    return ""


def _meta_text(ctx: Any) -> dict[str, str]:
    import csv

    path = ctx.settings.data_dir / "universes" / "ETF_meta.csv"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig") as fh:
        return {
            r["Symbol"]
            .strip()
            .upper(): f"{r.get('Underlying Asset', '')} {r.get('Underlying Key', '')}"
            for r in csv.DictReader(fh)
        }


@lru_cache(maxsize=2)
def _panel(  # noqa: PLR0917
    symbols: tuple[str, ...],
    exch: str,
    strategy_name: str,
    params: str,
    filters: str = "",
    exit_key: str = "",
) -> Panel:
    ctx = get_ctx()
    strategy = build_strategy(
        strategy_name, json.loads(params), *parse_filters_key(filters), exit_rule=exit_key
    )
    exit_col = COLUMNS["exit_long"]
    if strategy.values:
        raise ServiceError(
            f"{strategy_name} uses a limit entry or a level stop: run it on the Stock Trend Plan",
            422,
        )
    frames: dict[str, pd.DataFrame] = {}
    missing: list[str] = []
    for sym in symbols:
        info = ctx.store.series_info(f"{exch}:{sym}", D1.base)
        bars = None if info is None else ctx.loader.load(info.instrument, D1, None, None)
        if bars is None or bars.empty:
            missing.append(sym)
            continue
        prepared = strategy.prepare_frames(FrameSet(D1, {D1: bars}))
        idx = pd.DatetimeIndex(bars.index).tz_localize(None).normalize()
        f = pd.DataFrame(
            {
                "open": bars["open"].to_numpy(float),
                "high": bars["high"].to_numpy(float),
                "low": bars["low"].to_numpy(float),
                "close": bars["close"].to_numpy(float),
                "turnover": (bars["close"] * bars["volume"]).to_numpy(float),
                "entry": prepared[COLUMNS["entry_long"]].fillna(False).to_numpy(bool),
                "exit": (
                    prepared[exit_col].fillna(False).to_numpy(bool)
                    if exit_key and exit_col in prepared
                    else np.zeros(len(bars), bool)
                ),
            },
            index=idx,
        )
        for key, arr in gap_columns(strategy, bars, idx).items():
            f[key] = arr
        frames[sym] = f[~f.index.duplicated(keep="last")]
    if not frames:
        raise ServiceError("No ETF has stored daily data (backtestlab data fetch)", 422)
    names = sorted(frames)
    cal = pd.DatetimeIndex(sorted(set().union(*(f.index for f in frames.values()))))

    def wide(col: str, fill: Any) -> np.ndarray:
        return np.column_stack([frames[s][col].reindex(cal, fill_value=fill) for s in names])

    nifty = np.full(len(cal), np.nan)
    if BENCHMARK in frames:
        nifty = frames[BENCHMARK]["close"].reindex(cal).ffill().to_numpy(float)
    text = _meta_text(ctx)
    return Panel(
        dates=cal,
        symbols=names,
        open=wide("open", np.nan).astype(float),
        high=wide("high", np.nan).astype(float),
        close=wide("close", np.nan).astype(float),
        turnover=wide("turnover", np.nan).astype(float),
        entry=wide("entry", False).astype(bool),
        nifty_close=nifty,
        classes=_etf_classes(ctx),
        kinds={s: _kind(s, text.get(s, "")) for s in names},
        missing=missing,
        low=wide("low", np.nan).astype(float),
        exit_signal=wide("exit", False).astype(bool) if exit_key else None,
        gap={k: wide(f"gap_{k}", np.nan).astype(float) for k in GAP_KEYS}
        if fvg_call(strategy)
        else None,
    )


def limit_fill(open_: float, low: float, limit: float | None) -> float | None:
    """The buy price on a session: its open for a market order; for a limit order the open if
    it is at or below the limit, else the limit if the low traded *through* it (a bare touch of
    the limit is not counted as a fill: the queue ahead may take it), else None (not filled)."""
    if limit is None or open_ <= limit:
        return open_
    if not math.isnan(low) and low < limit:
        return limit
    return None


def _priority(panel: Panel, k: int, j: int, traded_value: float) -> float:
    """Fill order of same-day buys: the ranking score if the panel has one, else traded value."""
    if panel.score is None:
        return traded_value
    s = float(panel.score[k, j])
    return -math.inf if math.isnan(s) else s


def _nifty_ok(panel: Panel, length: int) -> np.ndarray:
    """Nifty close above its ``length``-day SMA, using only closes up to that day."""
    close = pd.Series(panel.nifty_close)
    sma = close.rolling(length).mean()
    return (close > sma).fillna(False).to_numpy(bool)


def _tp(req: TrendPlanRequest) -> float:
    """The target the run uses; ``run_*`` resolves a blank one before simulating."""
    return DEFAULT_TARGET_PCT if req.target_pct is None else req.target_pct


def _would_hit(
    panel: Panel, j: int, fill_idx: int, target_pct: float, end_idx: int
) -> dict[str, Any]:
    """Hypothetical outcome of buying ETF ``j`` at the open of day ``fill_idx``."""
    price = panel.open[fill_idx, j]
    last = end_idx - 1
    if math.isnan(price):
        return {}
    target = price * (1 + target_pct / 100)
    for k in range(fill_idx + 1, end_idx):
        o, h = panel.open[k, j], panel.high[k, j]
        if not math.isnan(o) and o >= target:
            return {"hit": True, "date": panel.dates[k], "price": float(o)}
        if not math.isnan(h) and h >= target:
            return {"hit": True, "date": panel.dates[k], "price": float(target)}
    closes = pd.Series(panel.close[fill_idx:end_idx, j]).dropna()
    mark = float(closes.iloc[-1]) if len(closes) else price
    return {"hit": False, "date": panel.dates[last], "price": mark}


def simulate(  # noqa: PLR0912, PLR0915, PLR0917
    panel: Panel,
    req: TrendPlanRequest,
    allowed: list[int],
    charges: Charges,
    start_idx: int,
    end_idx: int,
) -> dict[str, Any]:
    syms = panel.symbols
    n = len(syms)
    is_allowed = np.zeros(n, bool)
    is_allowed[allowed] = True
    equity_etf = panel.equity_flags or [panel.classes.get(s, "EQUITY") == "EQUITY" for s in syms]
    ok = _nifty_ok(panel, req.nifty_sma) if req.nifty_filter else np.ones(len(panel.dates), bool)
    t = _tp(req) / 100
    slots = slot_count(req.position_pct)
    closed_today: list[dict[str, Any]] = []
    cash = req.capital
    held: dict[int, dict[str, Any]] = {}
    pending: list[dict[str, Any]] = []
    done: list[dict[str, Any]] = []
    missed: list[dict[str, Any]] = []
    last_close = np.full(n, np.nan)
    prev_equity = req.capital
    curve: list[tuple[pd.Timestamp, float, float, int]] = []
    total_charges = 0.0

    def miss(order: dict[str, Any], reason: str, fill_idx: int | None) -> None:
        row = {"order": order, "reason": reason, "fill_idx": fill_idx, "pool": prev_equity}
        missed.append(row)

    def close_pos(j: int, day: pd.Timestamp, price: float, why: str = "") -> None:
        nonlocal cash, total_charges
        pos = held.pop(j)
        value = pos["units"] * price
        fee = charges(value, buy=False, on=day.date(), equity_etf=equity_etf[j])
        cash += value - fee
        total_charges += fee
        pos.update(
            exit_date=day, exit_price=price, exit_value=value, sell_charges=fee, exit_reason=why
        )
        done.append(pos)
        closed_today.append(pos)

    for k in range(start_idx, end_idx):
        day = panel.dates[k]
        today = day.date()
        o, h, c = panel.open[k], panel.high[k], panel.close[k]
        lo = (panel.low if panel.low is not None else panel.open)[k]

        # 1a. exits that fill at the open: a gap through the target (ETF), or - with strategy
        #     exits - a gap through the stop / target, or a rule / time exit decided yesterday
        for j in sorted(held):
            pos, tr = held[j], held[j].get("tracker")
            if math.isnan(o[j]):
                continue
            if tr is None:
                if pos["entry_idx"] < k and o[j] >= pos["target"]:
                    close_pos(j, day, float(o[j]))
            elif (hit := tr.at_open(k, float(o[j]))) is not None:
                close_pos(j, day, hit[0], hit[1])

        # 1b. buy orders from yesterday's signals, most traded first
        waiting = []
        for order in sorted(pending, key=lambda x: -x["priority"]):
            j = order["j"]
            lim = order.get("limit")
            fill = None if math.isnan(o[j]) else limit_fill(float(o[j]), float(lo[j]), lim)
            if fill is None:  # did not trade, or the limit was not reached today
                order["waited"] += 1
                if order["waited"] < (PENDING_BUY_SESSIONS if lim is None else panel.limit_bars):
                    waiting.append(order)
                elif lim is None:
                    miss(order, "ETF did not trade", None)
                else:
                    miss(order, f"Limit not reached in {panel.limit_bars} sessions", None)
                continue
            stop_lvl = order.get("stop_level")
            if stop_lvl is not None and fill <= stop_lvl:
                miss(order, "Opened at or below the stop: buy cancelled", None)
                continue
            order["fill_price"] = fill
            if j in held:
                miss(order, "Already holding this ETF", k)
                continue
            if len(held) >= slots:
                miss(order, f"All slots full (max {slots} open)", k)
                continue
            price = fill
            intended = req.position_pct / 100 * prev_equity
            budget = min(intended, cash)
            units = math.floor(budget / (price * (1 + FEE_HEADROOM)))
            if units < 1 or budget < MIN_FILL * intended:
                miss(
                    order,
                    "Not enough free cash"
                    if units >= 1 or cash < intended
                    else "Amount below one unit",
                    k,
                )
                continue
            value = units * price
            fee = charges(value, buy=True, on=today, equity_etf=equity_etf[j])
            if value + fee > cash:
                units -= 1
                if units < 1:
                    miss(order, "Not enough free cash", k)
                    continue
                value = units * price
                fee = charges(value, buy=True, on=today, equity_etf=equity_etf[j])
            cash -= value + fee
            total_charges += fee
            tracker = (
                Tracker(panel.plan, panel, j, k, price, order["signal_idx"]) if panel.plan else None
            )
            held[j] = {
                "tracker": tracker,
                "stop": None if tracker is None else tracker.stop0,
                "pool_before": prev_equity,
                "symbol": syms[j],
                "signal_date": order["signal_date"],
                "entry_idx": k,
                "entry_date": day,
                "entry_price": price,
                "target": (tracker.target if tracker else price * (1 + t)),
                "units": units,
                "invested": value,
                "buy_charges": fee,
                "traded_value": order["traded_value"],
            }
        pending = waiting

        # 1c. intraday exits (target: not on the buy day, the limit sell goes in after the fill;
        #     strategy stop: from the buy day, it goes in with the buy)
        for j in sorted(held):
            pos, tr = held[j], held[j].get("tracker")
            if tr is None:
                if pos["entry_idx"] < k and not math.isnan(h[j]) and h[j] >= pos["target"]:
                    close_pos(j, day, float(pos["target"]))
            elif (hit := tr.intraday(k, float(lo[j]), float(h[j]))) is not None:
                close_pos(j, day, hit[0], hit[1])

        # 1d. close: trail stops, schedule rule / time exits for the next open
        for j, pos in held.items():
            if pos.get("tracker") is not None:
                pos["tracker"].at_close(k, float(h[j]))

        # 2. close: mark the fund
        has = ~np.isnan(c)
        last_close[has] = c[has]
        equity = cash + sum(p["units"] * last_close[j] for j, p in held.items())
        curve.append((day, equity, cash, len(held)))
        prev_equity = equity
        for pos in closed_today:
            pos["pool_after"] = equity
        closed_today.clear()

        # 3. signals at the close
        if not ok[k]:
            continue
        busy = {o_["j"] for o_ in pending}
        for jx in np.flatnonzero(panel.entry[k] & is_allowed):
            j = int(jx)
            order = {
                "j": j,
                "signal_date": day,
                "signal_idx": k,
                "traded_value": float(panel.turnover[k, j]) if has[j] else 0.0,
                "waited": 0,
            }
            order["priority"] = _priority(panel, k, j, order["traded_value"])
            if panel.limit is not None:
                lim = float(panel.limit[k, j])
                if not lim > 0:  # NaN: no limit price on this bar, so no order
                    continue
                order["limit"] = lim
            if panel.stop_level is not None:
                sl = float(panel.stop_level[k, j])
                if not sl > 0:  # NaN: no stop level on this bar, so no order
                    continue
                order["stop_level"] = sl
            if j in held or j in busy:
                miss(order, "Already holding this ETF", k + 1 if k + 1 < end_idx else None)
            else:
                pending.append(order)

    last_day = panel.dates[end_idx - 1]
    final_pool = curve[-1][1]
    rows: list[dict[str, Any]] = []
    for pos in done + list(held.values()):
        j = syms.index(pos["symbol"])
        is_open = "exit_date" not in pos
        if is_open:
            price = float(last_close[j])
            pos.update(
                exit_date=None, exit_price=price, exit_value=pos["units"] * price, sell_charges=0.0
            )
        cost = pos["invested"] + pos["buy_charges"]
        pnl = pos["exit_value"] - pos["sell_charges"] - cost
        rows.append(
            {
                "taken": True,
                "symbol": pos["symbol"],
                "asset_class": panel.classes.get(pos["symbol"], ""),
                "signal_date": pos["signal_date"].date().isoformat(),
                "entry_date": pos["entry_date"].date().isoformat(),
                "entry_price": round(pos["entry_price"], 2),
                "units": pos["units"],
                "invested": round(pos["invested"], 2),
                "target_price": None if pos["target"] is None else round(pos["target"], 2),
                "stop_price": None if pos["stop"] is None else round(pos["stop"], 2),
                "exit_reason": "" if is_open else pos.get("exit_reason", ""),
                "exit_date": None if is_open else pos["exit_date"].date().isoformat(),
                "exit_price": round(pos["exit_price"], 2),
                "pool_before": round(pos["pool_before"], 2),
                "pool_after": round(final_pool if is_open else pos["pool_after"], 2),
                "charges": round(pos["buy_charges"] + pos["sell_charges"], 2),
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl / cost * 100, 2) if cost else None,
                "days_held": int(panel.dates.searchsorted(pos["exit_date"] or last_day))
                - int(panel.dates.searchsorted(pos["entry_date"])),
                "status": "OPEN" if is_open else ("WIN" if pnl > 0 else "LOSS"),
                "reason": "" if is_open else pos.get("exit_reason", ""),
            }
        )
    for m in missed:
        order, fill_idx = m["order"], m["fill_idx"]
        j = order["j"]
        if fill_idx is None and panel.plan is not None:
            # The signal's own result must never depend on a limit that lapsed: judge it as a
            # buy at the next session's open (the same bar the order was first working).
            nxt = order["signal_idx"] + 1
            if nxt < end_idx and not math.isnan(panel.open[nxt, j]):
                fill_idx = nxt
                m["reason"] += " - judged as a buy at the next open"
        row: dict[str, Any] = {
            "taken": False,
            "symbol": syms[j],
            "asset_class": panel.classes.get(syms[j], ""),
            "signal_date": order["signal_date"].date().isoformat(),
            "entry_date": None,
            "entry_price": None,
            "units": None,
            "invested": None,
            "target_price": None,
            "stop_price": None,
            "exit_reason": "",
            "exit_date": None,
            "exit_price": None,
            "pool_before": round(m["pool"], 2),
            "pool_after": round(m["pool"], 2),  # not taken: the pool did not change
            "charges": None,
            "pnl": None,
            "pnl_pct": None,
            "days_held": None,
            "status": "MISSED",
            "reason": m["reason"],
        }
        if fill_idx is not None and fill_idx < end_idx and panel.plan is not None:
            px = float(order.get("fill_price", panel.open[fill_idx, j]))
            hyp = walk(panel.plan, panel, j, fill_idx, order["signal_idx"], end_idx, px)
            if hyp:
                tr = hyp["tr"]
                row.update(
                    entry_date=panel.dates[fill_idx].date().isoformat(),
                    entry_price=round(px, 2),
                    target_price=None if tr.target is None else round(tr.target, 2),
                    stop_price=None if tr.stop0 is None else round(tr.stop0, 2),
                    exit_date=hyp["date"].date().isoformat() if hyp["hit"] else None,
                    exit_price=round(hyp["price"], 2),
                    exit_reason=hyp["reason"],
                    pnl_pct=round((hyp["price"] / px - 1) * 100, 2),
                    days_held=int(panel.dates.searchsorted(hyp["date"])) - fill_idx,
                    reason=m["reason"]
                    + (f" (would have exited: {hyp['reason']})" if hyp["hit"] else " (still open)"),
                )
        elif fill_idx is not None and fill_idx < end_idx:
            hyp = _would_hit(panel, j, fill_idx, _tp(req), end_idx)
            if hyp:
                px = float(panel.open[fill_idx, j])
                row.update(
                    entry_date=panel.dates[fill_idx].date().isoformat(),
                    entry_price=round(px, 2),
                    target_price=round(px * (1 + _tp(req) / 100), 2),
                    exit_date=hyp["date"].date().isoformat() if hyp["hit"] else None,
                    exit_price=round(hyp["price"], 2),
                    pnl_pct=round((hyp["price"] / px - 1) * 100, 2),
                    days_held=int(panel.dates.searchsorted(hyp["date"])) - fill_idx,
                    reason=m["reason"]
                    + (" (target would have hit)" if hyp["hit"] else " (target not hit yet)"),
                )
        rows.append(row)
    for order in pending:  # signal on the last bar: the order goes in at the next open
        j = order["j"]
        rows.append(
            {
                "taken": True,
                "symbol": syms[j],
                "asset_class": panel.classes.get(syms[j], ""),
                "signal_date": order["signal_date"].date().isoformat(),
                "entry_date": None,
                "entry_price": None,
                "units": None,
                "invested": None,
                "target_price": None,
                "stop_price": None,
                "exit_reason": "",
                "exit_date": None,
                "exit_price": None,
                "pool_before": round(final_pool, 2),
                "pool_after": None,
                "charges": None,
                "pnl": None,
                "pnl_pct": None,
                "days_held": None,
                "status": "PENDING",
                "reason": "Buy at the next open"
                if order.get("limit") is None
                else f"Buy limit at {order['limit']:.2f}, working {panel.limit_bars} sessions",
            }
        )
    rows.sort(key=lambda r: (r["signal_date"], r["symbol"]))
    return _report(rows, curve, req, total_charges, last_day)


def slot_count(position_pct: float) -> int:
    """How many trades may be open at once: the fund split into parts of ``position_pct``."""
    return max(1, int(100 / position_pct + 1e-6))


def _periods(
    frame: pd.DataFrame, closed: list[dict[str, Any]], freq: str, capital: float
) -> list[dict[str, Any]]:
    eq = frame["equity"]
    key = pd.DatetimeIndex(eq.index).to_period(freq)
    last = eq.groupby(key).last()
    prev = last.shift(1).fillna(capital).to_dict()
    out = []
    by: dict[str, list[dict[str, Any]]] = {}
    for r in closed:
        by.setdefault(str(pd.Period(r["exit_date"], freq)), []).append(r)
    for period, end_value in last.items():
        rs = by.get(str(period), [])
        start_value = float(prev[period])
        wins = sum(1 for r in rs if r["status"] == "WIN")
        out.append(
            {
                "period": str(period),
                "income": round(sum(r["pnl"] for r in rs), 2),
                "trades": len(rs),
                "wins": wins,
                "losses": len(rs) - wins,
                "equity_change": round(float(end_value) - start_value, 2),
                "start_value": round(start_value, 2),
                "end_value": round(float(end_value), 2),
                "return_pct": round((float(end_value) / start_value - 1) * 100, 2),
            }
        )
    return out


def signal_outcome(r: dict[str, Any]) -> str:
    """How one signal ended: WIN / LOSS (reached its exit), OPEN (still held, or would still be),
    NO_ENTRY (never got a fill). A taken trade is judged on its P&L after charges; a missed one
    on what it would have done at the same rules (before charges)."""
    if r["taken"]:
        return str(r["status"])
    if r["entry_date"] is None:
        return "NO_ENTRY"
    if r["exit_date"] is None or r["pnl_pct"] is None:
        return "OPEN"
    return "WIN" if r["pnl_pct"] > 0 else "LOSS"


def signal_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """What a set of signals did, judged on the signals alone (not on the fund's slots or cash).

    ``wins`` / ``losses`` are signals that reached their exit above / at-or-below the buy price,
    ``open`` are still held, ``no_entry`` never got a fill. ``win_rate_pct`` is wins over wins +
    losses; ``avg_win_pct`` / ``avg_loss_pct`` average the P&L % of the winners and the losers.
    A traded signal's P&L is after charges, one the fund skipped is what it would have done.
    """
    outcomes = [signal_outcome(r) for r in rows]
    pct = {
        o: [r["pnl_pct"] for r, x in zip(rows, outcomes, strict=True) if x == o] for o in outcomes
    }
    wins, losses = pct.get("WIN", []), pct.get("LOSS", [])
    done = [v for v in wins + losses if v is not None]
    days = [
        r["days_held"]
        for r, o in zip(rows, outcomes, strict=True)
        if o in ("WIN", "LOSS") and r["days_held"] is not None
    ]
    return {
        "signals": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "open": outcomes.count("OPEN"),
        "no_entry": outcomes.count("NO_ENTRY"),
        "win_rate_pct": round(len(wins) / (len(wins) + len(losses)) * 100, 1)
        if wins or losses
        else None,
        "avg_win_pct": round(float(np.mean(wins)), 2) if wins else None,
        "avg_loss_pct": round(float(np.mean(losses)), 2) if losses else None,
        "best_pct": round(max(done), 2) if done else None,
        "worst_pct": round(min(done), 2) if done else None,
        "avg_days_held": round(float(np.mean(days)), 1) if days else None,
    }


def by_symbol(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per instrument: its signals, how many made a profit or a loss, and each signal.

    A *signal* is every buy signal the strategy fired, whether or not the fund had a slot for it
    (a signal still waiting for its next open is not counted). See :func:`signal_stats`. Sorted
    by win rate, best first; ``signal_list`` is oldest first.
    """
    out: list[dict[str, Any]] = []
    for sym in sorted({r["symbol"] for r in rows}):
        rs = [r for r in rows if r["symbol"] == sym and r["status"] != "PENDING"]
        if not rs:
            continue
        out.append(
            {
                "symbol": sym,
                "asset_class": rs[0]["asset_class"],
                **signal_stats(rs),
                "signal_list": [
                    {
                        "signal_date": r["signal_date"],
                        "outcome": signal_outcome(r),
                        "entry_date": r["entry_date"],
                        "entry_price": r["entry_price"],
                        "exit_date": r["exit_date"],
                        "exit_price": r["exit_price"],
                        "pnl_pct": r["pnl_pct"],
                        "days_held": r["days_held"],
                        "reason": r["exit_reason"]
                        or ("Target hit" if r["exit_date"] is not None else ""),
                    }
                    for r in rs
                ],
            }
        )
    return sorted(out, key=lambda r: (-(r["win_rate_pct"] or -1), -r["signals"], r["symbol"]))


def _report(
    rows: list[dict[str, Any]],
    curve: list[tuple[pd.Timestamp, float, float, int]],
    req: TrendPlanRequest,
    total_charges: float,
    last_day: pd.Timestamp,
) -> dict[str, Any]:
    taken = [r for r in rows if r["taken"] and r["status"] != "PENDING"]
    closed = [r for r in taken if r["status"] != "OPEN"]
    wins = [r for r in closed if r["status"] == "WIN"]
    missed = [r for r in rows if r["status"] == "MISSED"]
    eq = pd.DataFrame(curve, columns=["date", "equity", "cash", "positions"]).set_index("date")
    eq.index = pd.DatetimeIndex(eq.index)
    if taken:  # the run starts at the first trade's signal, not at the first stored bar
        eq = eq[eq.index >= pd.Timestamp(min(r["signal_date"] for r in taken))]
    values = eq["equity"].to_numpy()
    dd = (values - np.maximum.accumulate(values)) / np.maximum.accumulate(values)
    final = float(values[-1])
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1 / 365.25)
    reasons: dict[str, int] = {}
    for r in missed:
        key = r["reason"].split(" (")[0]
        reasons[key] = reasons.get(key, 0) + 1
    return {
        "summary": {
            "final_value": round(final, 2),
            "profit": round(final - req.capital, 2),
            "total_return_pct": round((final / req.capital - 1) * 100, 2),
            "cagr_pct": round(((final / req.capital) ** (1 / years) - 1) * 100, 2)
            if final > 0
            else None,
            "max_drawdown_pct": round(float(dd.min()) * 100, 2),
            "signals": len(rows),
            "taken": len(taken),
            "missed": len(missed),
            "closed": len(closed),
            "wins": len(wins),
            "losses": len(closed) - len(wins),
            "open": len(taken) - len(closed),
            "pending": len(rows) - len(taken) - len(missed),
            "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else None,
            "realised_income": round(sum(r["pnl"] for r in closed), 2),
            "charges": round(total_charges, 2),
            "avg_invested_pct": round(float((1 - eq["cash"] / eq["equity"]).mean() * 100), 1),
            "missed_by_reason": reasons,
            "first_day": eq.index[0].date().isoformat(),
            "last_day": last_day.date().isoformat(),
        },
        "monthly": _periods(eq, closed, "M", req.capital),
        "yearly": _periods(eq, closed, "Y", req.capital),
        "equity": [
            {"date": d.date().isoformat(), "value": round(float(v), 2)}
            for d, v in zip(eq.index, eq["equity"], strict=True)
        ],
        "by_symbol": by_symbol(rows),
        "signal_summary": signal_stats([r for r in rows if r["status"] != "PENDING"]),
        "trades": rows,
    }


def run_trend_plan(req: TrendPlanRequest) -> dict[str, Any]:
    ctx = get_ctx()
    req = req.model_copy(update={"target_pct": resolve_target(req)})
    symbols = resolve_symbols(ctx, UniverseSelector(name="ETF"))
    if not symbols:
        raise ServiceError("The ETF universe has no symbols", 422)
    panel = _panel(
        tuple(sorted(symbols)),
        "NSE",
        req.strategy,
        params_key(req.strategy_params),
        filters_key(req),
        panel_key(req.exit_rules, own_exit_default=False),
    )
    own = build_strategy(req.strategy, req.strategy_params)
    panel = overlay(
        panel, req, target_pct=req.target_pct, strategy_has_exit="exit_long" in own.conditions
    )
    chosen = None if req.symbols is None else {x.strip().upper() for x in req.symbols}
    allowed = [i for i, s in enumerate(panel.symbols) if chosen is None or s in chosen]
    if not allowed:
        raise ServiceError("No ETFs selected", 422)
    first, last = window(req)
    start, end = day_start(first), day_start(last)
    dates = panel.dates
    s = 0 if start is None else int(dates.searchsorted(start.replace(tzinfo=None)))
    e = len(dates) if end is None else int(dates.searchsorted(end.replace(tzinfo=None), "right"))
    if e - s < 2:
        raise ServiceError("Fewer than two sessions of data in the chosen dates", 422)
    charges = Charges(_schedule(ctx) if req.costs else None)
    res = simulate(panel, req, allowed, charges, s, e)
    attach_gaps(res["trades"], panel)
    gaps = {(t["symbol"], t["signal_date"]): t.get("gap") for t in res["trades"]}
    for sym_row in res.get("by_symbol", []):  # the same gap on each signal of the Trade stats
        for sig in sym_row["signal_list"]:
            sig["gap"] = gaps.get((sym_row["symbol"], sig["signal_date"]))
    return clean(
        {
            "request": json.loads(req.model_dump_json()),
            "strategy": req.strategy,
            "etfs": len(allowed),
            "slots": slot_count(req.position_pct),
            "excluded": len(panel.symbols) - len(allowed),
            "missing": panel.missing,
            "exits": list(panel.plan.labels) if panel.plan else [f"Sell at +{req.target_pct:g}%"],
            "has_stop": bool(panel.plan and panel.plan.has_stop),
            **res,
        }
    )


def etf_options() -> dict[str, Any]:
    """Strategies the page can apply and the years the stored ETF data covers."""
    ctx = get_ctx()
    return options(ctx, [f"NSE:{s}" for s in resolve_symbols(ctx, UniverseSelector(name="ETF"))])


def list_etfs() -> list[dict[str, Any]]:
    """Every ETF of the universe with its class and gold / silver tag, for the page's picker."""
    ctx = get_ctx()
    classes = _etf_classes(ctx)
    text = _meta_text(ctx)
    return [
        {
            "symbol": s,
            "asset_class": classes.get(s, ""),
            "kind": _kind(s, text.get(s, "")),
            "name": text.get(s, "").split("  ")[0].strip(),
            "in_my_list": s in MY_ETFS,
        }
        for s in sorted(resolve_symbols(ctx, UniverseSelector(name="ETF")))
    ]
