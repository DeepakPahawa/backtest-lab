"""BTST results: replay a saved ``btst_momentum`` run through one cash pool.

The strategy has **no stop loss and no target**: every trade is bought at a session's close and
sold at the next session's open, whatever the price does. So every position is flat before the
next entries, and the pool is simple: on each signal day the pool (``capital`` at the start, or
always ``capital`` without compounding) is split equally across that day's signals.

Each slice earns the trade's **net** return % (after the Zerodha delivery charges the run booked
on its fixed-size trade), minus ``slippage_pct`` on both the buy and the sell. A slice is capped
at ``max_per_stock_pct`` of the pool and at ``max_pct_of_turnover`` of the stock's traded value
that day (``close x volume``); what does not fit stays in cash. ``tax_pct`` of each calendar
year's net profit (by sell date, after losses carried forward from earlier years) is paid out
of the pool when the year ends.

``exit_mode="intraday"`` replaces the next-open sale with a target / stop loss on the morning
after: from 9:15 the position is sold at ``target_pct`` above or ``stop_pct`` below the buy
price, whichever its 5-minute bars reach first (a bar that opens beyond a level fills at its
open; a bar that touches both counts as the stop), else at the ``exit_by`` price. Trades with
no stored 5-minute bars for that morning keep the next-open sale and are counted.

``exit_mode="next_day"`` holds through the whole next session using its daily bar: sold at the
target or stop if the day's high / low reaches it (at the open if it opens beyond one), else at
the day's close. A daily bar cannot say which came first when it reaches both, so that counts as
the stop (``BOTH``); with no stop loss the daily bar is exact.

``reality_check`` replays the same trades step by step from the frictionless ideal to the
settings asked for, so the effect of each assumption is visible.

Filters (excluded stocks, sectors, industries, or "stocks whose success rate in this run is
below X% over at least N trades") are applied before the replay, and the unfiltered replay is
returned alongside. Choosing stocks by their success rate in the same run is in-sample: it
shows what the filter does, not what it would have done live.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backtestlab.core.timeframe import Timeframe
from backtestlab.services.common import NotFoundError, clean, get_ctx, records
from backtestlab.services.results import open_store, resolve_run
from backtestlab.services.universes import sector_map

STRATEGY = "btst_momentum"
OPEN_MINUTE = 9 * 60 + 15
BAR_MINUTES = 5
SESSION_BARS = 75  # 09:15 .. 15:25 bar starts


class BtstRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str | None = Field(default=None, description="Saved run; default the latest one.")
    capital: float = Field(default=1_000_000.0, gt=0)
    compounding: bool = Field(
        default=True, description="Reinvest profits; False always sizes from the starting capital."
    )
    max_per_stock_pct: float = Field(default=20.0, gt=0, le=100)
    max_pct_of_turnover: float | None = Field(
        default=1.0, gt=0, le=100, description="Max % of the stock's traded value that day."
    )
    slippage_pct: float = Field(default=0.1, ge=0, le=5, description="Per side, % of price.")
    tax_pct: float = Field(default=20.0, ge=0, le=60, description="On each year's net profit.")
    exit_mode: Literal["next_open", "intraday", "next_day"] = "next_open"
    target_pct: float | None = Field(default=1.0, gt=0, le=50, description="Morning / next-day.")
    stop_pct: float | None = Field(default=1.0, gt=0, le=50, description="Morning / next-day.")
    exit_by: str = Field(default="10:00", description="Intraday exit: sell at this time, HH:MM.")
    start: date | None = None
    end: date | None = None
    exclude_symbols: list[str] = Field(default_factory=list)
    exclude_sectors: list[str] = Field(default_factory=list)
    exclude_industries: list[str] = Field(default_factory=list)
    min_success_pct: float | None = Field(
        default=None, ge=0, le=100, description="Drop stocks whose success rate is below this."
    )
    min_trades: int = Field(
        default=10, ge=1, description="Only stocks with at least this many trades are judged."
    )

    @field_validator("exit_by")
    @classmethod
    def _exit_by(cls, v: str) -> str:
        hh, mm = (int(x) for x in v.split(":"))
        minutes = hh * 60 + mm - OPEN_MINUTE
        if not (BAR_MINUTES <= minutes <= SESSION_BARS * BAR_MINUTES) or minutes % BAR_MINUTES:
            raise ValueError("exit_by must be a 5-minute mark from 09:20 to 15:30")
        return f"{hh:02d}:{mm:02d}"

    def exit_bars(self) -> int:
        hh, mm = (int(x) for x in self.exit_by.split(":"))
        return (hh * 60 + mm - OPEN_MINUTE) // BAR_MINUTES


@dataclass(frozen=True)
class Frictions:
    compounding: bool = True
    max_per_stock_pct: float = 100.0
    max_pct_of_turnover: float | None = None
    slippage_pct: float = 0.0
    tax_pct: float = 0.0

    @classmethod
    def of(cls, req: BtstRequest) -> Frictions:
        return cls(
            req.compounding,
            req.max_per_stock_pct,
            req.max_pct_of_turnover,
            req.slippage_pct,
            req.tax_pct,
        )


def btst_runs() -> list[dict[str, Any]]:
    df = open_store().runs(strategy=STRATEGY, status="COMPLETED")
    cols = ["id", "label", "start", "end", "started_at", "trades"]
    return records(df[[c for c in cols if c in df.columns]])


def _latest_run() -> str:
    runs = btst_runs()
    if not runs:
        raise NotFoundError(
            f"No completed {STRATEGY} run. Run `backtestlab backtest run {STRATEGY} ...` first."
        )
    return str(runs[0]["id"])


def _turnover(symbols: list[str]) -> pd.DataFrame:
    """Daily traded value (close x volume) of NSE equities, keyed by (symbol, date)."""
    con = get_ctx().store.duckdb()
    names = ", ".join("'" + s.replace("'", "''") + "'" for s in symbols)
    df = con.execute(
        "SELECT symbol, CAST(timestamp AS DATE) AS date, close * volume AS turnover "
        "FROM candles WHERE exchange = 'NSE' AND segment = 'EQUITY' AND timeframe = '1D' "
        f"AND symbol IN ({names})"
    ).df()
    df["date"] = pd.to_datetime(df["date"])
    out: pd.DataFrame = df.drop_duplicates(["symbol", "date"])
    return out


@lru_cache(maxsize=4)
def _load(rid: str) -> pd.DataFrame:
    df = open_store().trades([rid])
    if df.empty:
        raise NotFoundError(f"Run {rid} has no trades")
    classes = sector_map(get_ctx()).classify_all()

    def sector(sym: str, industry: Any) -> str:
        c = classes.get(sym)
        return (c.macro_sector if c is not None else None) or industry or "Unknown"

    out = pd.DataFrame(
        {
            "symbol": df["symbol"],
            "industry": df["industry"].fillna("Unknown"),
            "date": df["entry_time"].dt.tz_localize(None).dt.normalize(),
            "exit_date": df["exit_time"].dt.tz_localize(None).dt.normalize(),
            "entry_price": df["entry_price"],
            "exit_price": df["exit_price"],
            "net_ret": df["return_pct"].astype(float),
            "gap": (df["exit_price"] / df["entry_price"] - 1) * 100,
        }
    )
    out["sector"] = [sector(s, i) for s, i in zip(out["symbol"], out["industry"], strict=True)]
    out = out.merge(_turnover(sorted(out["symbol"].unique())), on=["symbol", "date"], how="left")
    out = out.sort_values(["date", "symbol"]).reset_index(drop=True)
    out["tid"] = np.arange(len(out))
    out["cost_pct"] = out["gap"] - out["net_ret"]  # charges as % of the buy value
    return out


def load_trades(run_id: str | None) -> tuple[str, pd.DataFrame]:
    rid = resolve_run(open_store(), run_id) if run_id else _latest_run()
    return rid, _load(rid).copy()


def _intraday_version() -> tuple[int, int]:
    row = (
        get_ctx()
        .store.meta.conn.execute(
            "SELECT count(*), coalesce(sum(rows), 0) FROM series WHERE timeframe = ?",
            (Timeframe.M5.value,),
        )
        .fetchone()
    )
    return int(row[0]), int(row[1])


@lru_cache(maxsize=2)
def _mornings(rid: str, version: tuple[int, int]) -> np.ndarray:
    """5-minute OHLC of each trade's exit session: shape (4, trades, 75), NaN where missing."""
    t = _load(rid)
    arr = np.full((4, len(t), SESSION_BARS), np.nan)
    if version[0] == 0:
        return arr
    con = get_ctx().store.duckdb()
    wanted = t[["tid", "symbol", "exit_date"]].copy()
    wanted["d"] = wanted["exit_date"].dt.date
    con.register("wanted", wanted[["tid", "symbol", "d"]])
    bars = con.execute(
        "SELECT w.tid, (date_part('hour', c.timestamp) * 60 + date_part('minute', c.timestamp)"
        f" - {OPEN_MINUTE}) // {BAR_MINUTES} AS bar, c.open, c.high, c.low, c.close "
        "FROM candles c JOIN wanted w ON c.symbol = w.symbol "
        "AND CAST(c.timestamp AS DATE) = w.d "
        "WHERE c.exchange = 'NSE' AND c.segment = 'EQUITY' "
        f"AND c.timeframe = '{Timeframe.M5.value}'"
    ).df()
    bars = bars[(bars["bar"] >= 0) & (bars["bar"] < SESSION_BARS)]
    rows, cols = bars["tid"].to_numpy(int), bars["bar"].to_numpy(int)
    for k, col in enumerate(("open", "high", "low", "close")):
        arr[k, rows, cols] = bars[col].to_numpy(float)
    return arr


def intraday_exit(
    entry: np.ndarray,
    bars: np.ndarray,
    n_bars: int,
    target_pct: float | None,
    stop_pct: float | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Exit price and reason (TARGET / STOP / TIME / NO_DATA) per trade, from 5-minute bars.

    ``bars`` is (4, trades, 75) open/high/low/close from 09:15. Bars are walked in order; a bar
    opening beyond a level fills at its open, a bar touching both levels counts as the stop.
    Otherwise the trade is sold at the last close at or before bar ``n_bars - 1``.
    """
    o, h, lo, c = (bars[k, :, :n_bars] for k in range(4))
    n = len(entry)
    tgt = entry * (1 + target_pct / 100) if target_pct else np.full(n, np.inf)
    stp = entry * (1 - stop_pct / 100) if stop_pct else np.full(n, -np.inf)
    price = np.full(n, np.nan)
    reason = np.full(n, "", dtype=object)
    open_ = np.ones(n, dtype=bool)
    for j in range(n_bars):
        live = open_ & ~np.isnan(c[:, j])
        if not live.any():
            continue
        oj, hj, lj = o[:, j], h[:, j], lo[:, j]
        cases = (
            (live & (oj <= stp), oj, "STOP"),
            (live & (oj >= tgt), oj, "TARGET"),
            (live & (lj <= stp), stp, "STOP"),
            (live & (hj >= tgt), tgt, "TARGET"),
        )
        for mask, px, why in cases:
            m = mask & open_
            price[m] = px[m]
            reason[m] = why
            open_ &= ~m
    has_data = ~np.isnan(c).all(axis=1)
    timed = open_ & has_data
    if timed.any():
        filled = pd.DataFrame(c[timed]).ffill(axis=1).to_numpy()[:, -1]
        price[timed] = filled
        reason[timed] = "TIME"
    reason[~has_data] = "NO_DATA"
    return price, reason


@lru_cache(maxsize=2)
def _next_days(rid: str) -> np.ndarray:
    """Daily OHLC of each trade's exit session: shape (4, trades), NaN where missing."""
    t = _load(rid)
    con = get_ctx().store.duckdb()
    wanted = t[["tid", "symbol", "exit_date"]].copy()
    wanted["d"] = wanted["exit_date"].dt.date
    con.register("wanted_days", wanted[["tid", "symbol", "d"]])
    df = con.execute(
        "SELECT w.tid, any_value(c.open) o, any_value(c.high) h, any_value(c.low) l, "
        "any_value(c.close) c FROM candles c JOIN wanted_days w ON c.symbol = w.symbol "
        "AND CAST(c.timestamp AS DATE) = w.d WHERE c.exchange = 'NSE' "
        "AND c.segment = 'EQUITY' AND c.timeframe = '1D' GROUP BY w.tid"
    ).df()
    arr = np.full((4, len(t)), np.nan)
    rows = df["tid"].to_numpy(int)
    for k, col in enumerate(("o", "h", "l", "c")):
        arr[k, rows] = df[col].to_numpy(float)
    return arr


def daily_exit(
    entry: np.ndarray, day: np.ndarray, target_pct: float | None, stop_pct: float | None
) -> tuple[np.ndarray, np.ndarray]:
    """Exit price and reason (TARGET / STOP / BOTH / CLOSE / NO_DATA) from the exit day's bar.

    ``day`` is (4, trades) open/high/low/close. An open beyond a level fills at the open; a day
    reaching both levels counts as the stop (``BOTH``); otherwise the trade sells at the close.
    """
    o, h, lo, c = day
    n = len(entry)
    tgt = entry * (1 + target_pct / 100) if target_pct else np.full(n, np.inf)
    stp = entry * (1 - stop_pct / 100) if stop_pct else np.full(n, -np.inf)
    hit_s, hit_t = lo <= stp, h >= tgt
    conds = [np.isnan(c), o <= stp, o >= tgt, hit_s & hit_t, hit_s, hit_t]
    price = np.select(conds, [np.nan, o, o, stp, stp, tgt], default=c)
    reason = np.select(
        conds, ["NO_DATA", "STOP", "TARGET", "BOTH", "STOP", "TARGET"], default="CLOSE"
    ).astype(object)
    return price, reason


def apply_exit(req: BtstRequest, rid: str, trades: pd.DataFrame) -> pd.DataFrame:
    """Re-price each trade's sale under ``req``'s exit rule (``exit_reason`` column added)."""
    t = trades.copy()
    if req.exit_mode == "next_open":
        t["exit_reason"] = "NEXT_OPEN"
        return t
    entry = t["entry_price"].to_numpy(float)
    if req.exit_mode == "next_day":
        day = _next_days(rid)[:, t["tid"].to_numpy()]
        price, reason = daily_exit(entry, day, req.target_pct, req.stop_pct)
    else:
        bars = _mornings(rid, _intraday_version())[:, t["tid"].to_numpy()]
        price, reason = intraday_exit(entry, bars, req.exit_bars(), req.target_pct, req.stop_pct)
    use = reason != "NO_DATA"
    gap = np.where(use, (price / t["entry_price"].to_numpy() - 1) * 100, t["gap"].to_numpy())
    t["gap"] = gap
    t["net_ret"] = gap - t["cost_pct"].to_numpy()
    t["exit_reason"] = reason
    return t


def _exits(t: pd.DataFrame) -> list[dict[str, Any]]:
    order = ["TARGET", "STOP", "BOTH", "TIME", "CLOSE", "NEXT_OPEN", "NO_DATA"]
    rows = []
    for why, g in t.groupby("exit_reason"):
        rows.append(
            {
                "reason": why,
                "trades": len(g),
                "share_pct": len(g) / len(t) * 100,
                "avg_gross_pct": g["gap"].mean(),
                "avg_ret_pct": g["ret"].mean(),
                "profit": g["profit"].sum(),
            }
        )
    return sorted(rows, key=lambda r: order.index(r["reason"]) if r["reason"] in order else 9)


def stock_stats(trades: pd.DataFrame) -> pd.DataFrame:
    g = trades.groupby("symbol")
    return pd.DataFrame(
        {
            "trades": g.size(),
            "success_pct": g["net_ret"].apply(lambda r: (r > 0).mean() * 100),
        }
    )


def _filter(req: BtstRequest, trades: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    t = trades
    if req.start:
        t = t[t["date"] >= pd.Timestamp(req.start)]
    if req.end:
        t = t[t["date"] <= pd.Timestamp(req.end)]
    drop = {s.upper() for s in req.exclude_symbols}
    if req.min_success_pct is not None:
        st = stock_stats(t)
        weak = st[(st["trades"] >= req.min_trades) & (st["success_pct"] < req.min_success_pct)]
        drop |= set(weak.index)
    if req.exclude_sectors:
        drop |= set(t.loc[t["sector"].isin(req.exclude_sectors), "symbol"])
    if req.exclude_industries:
        drop |= set(t.loc[t["industry"].isin(req.exclude_industries), "symbol"])
    present = set(t["symbol"])
    return t[~t["symbol"].isin(drop)], sorted(drop & present)


@dataclass
class Sim:
    trades: pd.DataFrame
    """The input trades plus ``ret`` (after slippage), ``invested`` and ``profit``."""
    taxes: pd.Series
    """Tax paid per calendar year (index: year)."""


def simulate(trades: pd.DataFrame, capital: float, f: Frictions | None = None) -> Sim:
    """Replay ``trades`` through the pool; see the module docstring for the rules."""
    f = f or Frictions()
    t = trades.copy()
    t["ret"] = t["net_ret"] - 2 * f.slippage_pct
    invested = np.zeros(len(t))
    profit = np.zeros(len(t))
    capped = np.zeros(len(t), dtype=bool)
    rets = t["ret"].to_numpy()
    turnover = t["turnover"].to_numpy(dtype=float) if "turnover" in t else np.full(len(t), np.inf)
    exit_year = t["exit_date"].dt.year.to_numpy()
    year_profit: dict[int, float] = {}
    taxes: dict[int, float] = {}
    pool = capital

    carried = 0.0  # unused losses carried forward (short-term losses: up to 8 years in India)

    def settle(before: int) -> None:
        nonlocal pool, carried
        for y in sorted(y for y in year_profit if y < before and y not in taxes):
            taxable = year_profit[y] - carried
            carried = max(0.0, -taxable)
            tax = max(0.0, taxable) * f.tax_pct / 100.0
            taxes[y] = tax
            pool -= tax

    for day, idx in sorted(t.groupby("date").indices.items()):
        settle(pd.Timestamp(str(day)).year)
        base = pool if f.compounding else capital
        base = max(base, 0.0)
        slice_ = np.full(len(idx), min(base / len(idx), base * f.max_per_stock_pct / 100.0))
        if f.max_pct_of_turnover is not None:
            cap = np.nan_to_num(turnover[idx], nan=np.inf) * f.max_pct_of_turnover / 100.0
            capped[idx] = cap < slice_
            slice_ = np.minimum(slice_, cap)
        p = slice_ * rets[idx] / 100.0
        invested[idx] = slice_
        profit[idx] = p
        pool += float(p.sum())
        for y, v in zip(exit_year[idx], p, strict=True):
            year_profit[int(y)] = year_profit.get(int(y), 0.0) + float(v)
    settle(10_000)
    t["invested"] = invested
    t["profit"] = profit
    t["capped"] = capped
    return Sim(t, pd.Series(taxes, dtype=float))


def _group(t: pd.DataFrame, key: str) -> list[dict[str, Any]]:
    rows = []
    for k, g in t.groupby(key):
        wins = g["profit"][g["profit"] > 0].sum()
        losses = -g["profit"][g["profit"] < 0].sum()
        rows.append(
            {
                key: k,
                "trades": len(g),
                "success_pct": (g["ret"] > 0).mean() * 100,
                "gross_success_pct": (g["gap"] > 0).mean() * 100,
                "avg_net_ret_pct": g["ret"].mean(),
                "profit": g["profit"].sum(),
                "profit_factor": wins / losses if losses else None,
            }
        )
    return sorted(rows, key=lambda r: r["profit"], reverse=True)


def _equity(sim: Sim, capital: float) -> pd.Series:
    t = sim.trades
    flows = t.groupby("exit_date")["profit"].sum()
    if len(sim.taxes):
        paid = pd.Series(
            -sim.taxes.to_numpy(),
            index=[pd.Timestamp(int(y), 12, 31) for y in sim.taxes.index],
        )
        flows = pd.concat([flows, paid]).groupby(level=0).sum()
    flows = flows.sort_index()
    eq = capital + flows.cumsum()
    start = pd.Series([capital], index=[flows.index[0] - pd.Timedelta(days=1)])
    out: pd.Series = pd.concat([start, eq])
    return out


def _summary(sim: Sim, capital: float) -> dict[str, Any]:
    t = sim.trades
    if t.empty:
        return {"trades": 0, "final": capital, "profit": 0.0, "return_pct": 0.0}
    eq = _equity(sim, capital)
    final = float(eq.iloc[-1])
    years = max((t["exit_date"].max() - t["date"].min()).days / 365.25, 1 / 365.25)
    dd = (eq / eq.cummax() - 1) * 100
    wins = t["profit"][t["profit"] > 0].sum()
    losses = -t["profit"][t["profit"] < 0].sum()
    return {
        "trades": len(t),
        "stocks": int(t["symbol"].nunique()),
        "days": int(t["date"].nunique()),
        "first": t["date"].min().date().isoformat(),
        "last": t["exit_date"].max().date().isoformat(),
        "final": final,
        "profit": final - capital,
        "return_pct": (final / capital - 1) * 100,
        "cagr_pct": ((final / capital) ** (1 / years) - 1) * 100 if final > 0 else None,
        "max_drawdown_pct": float(dd.min()),
        "success_pct": (t["ret"] > 0).mean() * 100,
        "gross_success_pct": (t["gap"] > 0).mean() * 100,
        "avg_net_ret_pct": t["ret"].mean(),
        "avg_gap_pct": t["gap"].mean(),
        "profit_factor": wins / losses if losses else None,
        "trading_profit": float(t["profit"].sum()),
        "tax_paid": float(sim.taxes.sum()),
        "max_invested": float(t["invested"].max()),
        "avg_invested": float(t["invested"].mean()),
        "liquidity_capped_trades": int(t["capped"].sum()),
    }


def _by_year(sim: Sim, capital: float) -> list[dict[str, Any]]:
    t = sim.trades
    rows = []
    pool = capital
    for year, g in t.groupby(t["exit_date"].dt.year):
        profit = float(g["profit"].sum())
        tax = float(sim.taxes.get(int(year), 0.0))
        rows.append(
            {
                "year": int(year),
                "start": pool,
                "profit": profit,
                "tax": tax,
                "end": pool + profit - tax,
                "return_pct": (profit - tax) / pool * 100 if pool > 0 else None,
                "trades": len(g),
                "success_pct": (g["ret"] > 0).mean() * 100,
                "avg_ret_pct": g["ret"].mean(),
                "avg_invested": float(g["invested"].mean()),
            }
        )
        pool += profit - tax
    return rows


def _report(sim: Sim, capital: float) -> dict[str, Any]:
    t = sim.trades
    eq = _equity(sim, capital) if len(t) else pd.Series(dtype=float)
    dd = (eq / eq.cummax() - 1) * 100 if len(eq) else eq
    return {
        "summary": _summary(sim, capital),
        "by_year": _by_year(sim, capital),
        "by_symbol": _group(t, "symbol"),
        "by_sector": _group(t, "sector"),
        "by_industry": _group(t, "industry"),
        "equity": [
            {"date": d.date().isoformat(), "equity": float(v), "drawdown_pct": float(x)}
            for d, v, x in zip(eq.index, eq.to_numpy(), dd.to_numpy(), strict=True)
        ],
    }


def reality_check(trades: pd.DataFrame, capital: float, f: Frictions) -> list[dict[str, Any]]:
    """The same trades from the frictionless ideal to ``f``, one assumption at a time."""
    ideal = Frictions()
    steps = [
        ("Ideal: whole pool every night, no slippage, no tax", ideal),
        (
            f"Max {f.max_per_stock_pct:g}% of the pool per stock",
            Frictions(max_per_stock_pct=f.max_per_stock_pct),
        ),
    ]
    last = steps[-1][1]
    if f.max_pct_of_turnover is not None:
        last = Frictions(
            max_per_stock_pct=f.max_per_stock_pct, max_pct_of_turnover=f.max_pct_of_turnover
        )
        steps.append((f"Max {f.max_pct_of_turnover:g}% of the stock's traded value that day", last))
    if f.slippage_pct:
        last = Frictions(
            max_per_stock_pct=last.max_per_stock_pct,
            max_pct_of_turnover=last.max_pct_of_turnover,
            slippage_pct=f.slippage_pct,
        )
        steps.append((f"Slippage {f.slippage_pct:g}% on the buy and on the sell", last))
    if f.tax_pct:
        last = Frictions(
            max_per_stock_pct=last.max_per_stock_pct,
            max_pct_of_turnover=last.max_pct_of_turnover,
            slippage_pct=last.slippage_pct,
            tax_pct=f.tax_pct,
        )
        steps.append((f"Tax {f.tax_pct:g}% on each year's profit", last))
    if not f.compounding:
        steps.append(("No compounding: always trade the starting capital", f))
    out = []
    for label, fr in steps:
        s = _summary(simulate(trades, capital, fr), capital)
        out.append({"step": label, **{k: s.get(k) for k in _CHECK_KEYS}})
    return out


_CHECK_KEYS = ("final", "cagr_pct", "success_pct", "avg_net_ret_pct", "max_drawdown_pct")


def slippage_table(trades: pd.DataFrame, capital: float, f: Frictions) -> list[dict[str, Any]]:
    """Final amount and success rate at several slippage levels, other settings as asked."""
    out = []
    for slip in (0.0, 0.05, 0.1, 0.15, 0.2, 0.3):
        fr = Frictions(f.compounding, f.max_per_stock_pct, f.max_pct_of_turnover, slip, f.tax_pct)
        s = _summary(simulate(trades, capital, fr), capital)
        out.append({"slippage_pct": slip, **{k: s.get(k) for k in _CHECK_KEYS}})
    return out


def run_btst(req: BtstRequest) -> dict[str, Any]:
    rid, trades = load_trades(req.run_id)
    trades = apply_exit(req, rid, trades)
    filtered, excluded = _filter(req, trades)
    base = req.model_copy(
        update={
            "exclude_symbols": [],
            "exclude_sectors": [],
            "exclude_industries": [],
            "min_success_pct": None,
        }
    )
    baseline, _ = _filter(base, trades)
    f = Frictions.of(req)
    sim = simulate(filtered, req.capital, f)
    base_sim = simulate(baseline, req.capital, f)
    meta = baseline[["symbol", "sector", "industry"]].drop_duplicates("symbol")
    return clean(
        {
            "run_id": rid,
            "capital": req.capital,
            "settings": f.__dict__,
            "excluded": excluded,
            "stocks": meta.sort_values("symbol").to_dict("records"),
            "result": _report(sim, req.capital) | {"exits": _exits(sim.trades)},
            "exit": {
                "mode": req.exit_mode,
                "target_pct": req.target_pct,
                "stop_pct": req.stop_pct,
                "exit_by": req.exit_by,
                "intraday_coverage_pct": float((filtered["exit_reason"] != "NO_DATA").mean() * 100)
                if len(filtered)
                else 0.0,
            },
            "baseline": _summary(base_sim, req.capital),
            "reality_check": reality_check(filtered, req.capital, f) if len(filtered) else [],
            "slippage": slippage_table(filtered, req.capital, f) if len(filtered) else [],
        }
    )


GRID_TARGETS: tuple[float | None, ...] = (0.5, 1.0, 1.5, 2.0, 3.0, None)
GRID_STOPS: tuple[float | None, ...] = (0.5, 1.0, 1.5, 2.0, 3.0, None)
DAY_TARGETS: tuple[float | None, ...] = (1.0, 2.0, 3.0, 4.0, 5.0, None)
DAY_STOPS: tuple[float | None, ...] = (1.0, 2.0, 3.0, 5.0, None)


def exit_grid(req: BtstRequest) -> dict[str, Any]:
    """Every target x stop pair (and the next-open sale) with the request's other settings.

    The pairs are morning exits (5-minute data), or next-day ones when ``req.exit_mode`` is
    ``next_day``.
    """
    rid, trades = load_trades(req.run_id)
    f = Frictions.of(req)
    cells = []
    pairs: list[tuple[str, float | None, float | None]] = [("next_open", None, None)]
    if req.exit_mode == "next_day":
        pairs += [("next_day", tg, sp) for tg in DAY_TARGETS for sp in DAY_STOPS]
    else:
        pairs += [("intraday", tg, sp) for tg in GRID_TARGETS for sp in GRID_STOPS]
    for mode, tg, sp in pairs:
        r = req.model_copy(update={"exit_mode": mode, "target_pct": tg, "stop_pct": sp})
        filtered, _ = _filter(r, apply_exit(r, rid, trades))
        sim = simulate(filtered, req.capital, f)
        s = _summary(sim, req.capital)
        cells.append(
            {
                "mode": mode,
                "target_pct": tg,
                "stop_pct": sp,
                **{k: s.get(k) for k in _CHECK_KEYS},
            }
        )
    grid_mode = "next_day" if req.exit_mode == "next_day" else "intraday"
    return clean({"run_id": rid, "mode": grid_mode, "exit_by": req.exit_by, "cells": cells})
