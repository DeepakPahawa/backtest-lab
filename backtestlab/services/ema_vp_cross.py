"""EMA Cross + Volume page: the ``any_ema_vp_cross`` strategy on one stock or ETF.

Rules (the strategy's own, ``strategies/any_ema_vp_cross.yaml``; this page adds none):

* **Input**: one NSE symbol with stored daily bars (any stock or ETF), the strategy's params
  (blank = its defaults), an optional From / To year (blank = all stored data), the starting
  capital and whether Zerodha charges apply.
* **Signal**: on a closed daily bar, EMA(fast) crosses above EMA(slow) and the setup (the
  ``setup_bars`` bars up to and including the cross) passes every enabled check: a confirmed
  bullish RSI divergence (``use_div``), the setup's lowest low inside the previous completed
  month's Volume Profile value area (``use_vp``), a setup bar with volume at least
  ``vol_mult`` x its prior average, and the liquidity floor.
* **Fill**: the next bar's open, the whole fund (``pct_equity`` 100 %), one position at a time.
  Charges are the dated Zerodha delivery schedule (``cost_model="zerodha"``) or none.
* **Exit**: EMA(fast) crosses back below EMA(slow) (filled at the next open), or the ATR stop
  ``stop_atr`` x ATR(14) below the entry, checked on each bar's low (a gap fills at the open).
* **Win / loss**: a trade with a positive / negative net P&L after charges.
* **Period**: indicators are computed on the whole stored history; trading starts on 1 January
  of the From year and stops on 31 December of the To year, so a late start is warmed up.

The run goes through the normal backtest engine and is saved like any run (it shows on the Runs
page). The ``crosses`` table lists **every** EMA cross up in the period with the result of
each check, evaluated with the same expressions as the strategy (``CHECKS``), so you can see why
a cross was or was not a trade. ``go`` equals the strategy's buy signal (a test holds this).
"""

from __future__ import annotations

from contextlib import suppress
from datetime import date
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backtestlab.core.interfaces import FrameSet
from backtestlab.core.timeframe import Timeframe
from backtestlab.sdk.expr import Evaluator, parse
from backtestlab.services import backtests as bt
from backtestlab.services import results as res
from backtestlab.services.common import NotFoundError, ServiceError, clean, get_ctx
from backtestlab.services.universes import UniverseSelector

STRATEGY = "any_ema_vp_cross"
D1 = Timeframe.D1
LABEL = "EMA Cross + Volume page"

# Each check, word for word as in the strategy's entry_long (go = all enabled checks).
CHECKS: dict[str, str] = {
    "cross": "crossover(EMA(fast, close), EMA(slow, close))",
    "divergence": "RSI_DIV(rsi_len=rsi_len, pivot_left=pivot_left, pivot_right=pivot_right, "
    "os_level=os_level).bull_age < setup_bars",
    "vp_level": "between(lowest(low, setup_bars), VOLUME_PROFILE(value_area_pct=va_pct).val, "
    "VOLUME_PROFILE(value_area_pct=va_pct).vah)",
    "volume": "highest(volume / average(volume, vol_len)[1], setup_bars) >= vol_mult",
    "liquid": "average(volume, vol_len) * close > min_turnover and close > min_price",
}
SERIES: dict[str, str] = {
    "ema_fast": "EMA(fast, close)",
    "ema_slow": "EMA(slow, close)",
    "poc": "VOLUME_PROFILE(value_area_pct=va_pct).poc",
    "val": "VOLUME_PROFILE(value_area_pct=va_pct).val",
    "vah": "VOLUME_PROFILE(value_area_pct=va_pct).vah",
    "setup_low": "lowest(low, setup_bars)",
    "vol_ratio": "highest(volume / average(volume, vol_len)[1], setup_bars)",
}


class EmaVpCrossRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, description="NSE stock or ETF with stored daily bars")
    strategy_params: dict[str, Any] = Field(
        default_factory=dict, description="Overrides of the strategy's params (blank: defaults)"
    )
    start_year: int | None = Field(default=None, ge=1990, le=2100)
    end_year: int | None = Field(default=None, ge=1990, le=2100)
    capital: float = Field(default=1_000_000.0, gt=0)
    costs: bool = True

    @model_validator(mode="after")
    def _years(self) -> EmaVpCrossRequest:
        self.symbol = self.symbol.strip().upper()
        if self.start_year and self.end_year and self.start_year > self.end_year:
            raise ValueError("From year must not be after To year")
        return self


class SymbolChoice(BaseModel):
    symbol: str
    kind: str = Field(description="stock (NIFTY 500), etf, or other")
    name: str = ""
    first: date | None
    last: date | None


class Bar(BaseModel):
    time: str
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None
    ema_fast: float | None
    ema_slow: float | None
    poc: float | None
    val: float | None
    vah: float | None


class Cross(BaseModel):
    time: str
    close: float | None
    setup_low: float | None
    vol_ratio: float | None
    divergence: bool
    vp_level: bool
    volume: bool
    liquid: bool
    go: bool


class TradeRow(BaseModel):
    entry_time: str
    entry_price: float | None
    exit_time: str | None
    exit_price: float | None
    quantity: float | None
    net_pnl: float | None
    return_pct: float | None
    exit_reason: str | None
    outcome: str | None


class EquityRow(BaseModel):
    time: str
    equity: float
    drawdown_pct: float


class EmaVpCrossResult(BaseModel):
    symbol: str
    kind: str
    run_id: str
    first_day: str | None
    last_day: str | None
    params: dict[str, Any]
    summary: dict[str, float | None]
    bars: list[Bar]
    crosses: list[Cross]
    trades: list[TradeRow]
    equity: list[EquityRow]
    notes: list[str]


def _kinds() -> dict[str, tuple[str, str]]:
    from backtestlab.services.etf_trend_plan import list_etfs
    from backtestlab.services.stock_trend_plan import list_stocks

    out: dict[str, tuple[str, str]] = {}
    with suppress(ServiceError):  # a missing universe just leaves those symbols "other"
        out |= {s["symbol"]: ("stock", s.get("industry") or "") for s in list_stocks()}
    with suppress(ServiceError):
        out |= {e["symbol"]: ("etf", e.get("name") or "") for e in list_etfs()}
    return out


def list_symbols() -> list[SymbolChoice]:
    """Every NSE symbol with stored daily bars, tagged stock / etf / other."""
    from backtestlab.services.volume_profile import list_symbols as stored

    kinds = _kinds()
    out = []
    for s in stored():
        kind, name = kinds.get(s.symbol, ("other", ""))
        out.append(SymbolChoice(symbol=s.symbol, kind=kind, name=name, first=s.first, last=s.last))
    return out


def evaluate(bars: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    """Every check (bool) and chart series (float) of ``CHECKS`` / ``SERIES`` on ``bars``."""
    fs = FrameSet(D1, {D1: bars})
    ev = Evaluator(fs, params)
    out = pd.DataFrame(index=bars.index)
    for name, text in CHECKS.items():
        out[name] = ev.condition(parse(text.lower()), D1).astype(bool)
    for name, text in SERIES.items():
        v = ev.eval(parse(text.lower()), D1)
        out[name] = v if isinstance(v, pd.Series) else pd.Series(float(v), index=bars.index)
    p = params
    out["go"] = (
        out["cross"]
        & (out["divergence"] | (p["use_div"] < 1))
        & (out["vp_level"] | (p["use_vp"] < 1))
        & out["volume"]
        & out["liquid"]
    )
    return out


def _f(v: Any) -> float | None:
    return None if v is None or pd.isna(v) else float(v)


def run_ema_vp_cross(req: EmaVpCrossRequest) -> EmaVpCrossResult:
    ctx = get_ctx()
    key = f"NSE:{req.symbol}"
    info = ctx.store.series_info(key, D1.base)
    if info is None:
        raise NotFoundError(f"No stored daily bars for {req.symbol}")
    strategy = bt.make_strategy(STRATEGY, req.strategy_params)
    params = strategy.params.model_dump()
    start = date(req.start_year, 1, 1) if req.start_year else None
    end = date(req.end_year, 12, 31) if req.end_year else None
    out = bt.run_backtests(
        bt.BacktestRequest(
            strategy=STRATEGY,
            params=req.strategy_params,
            universe=UniverseSelector(symbols=[req.symbol]),
            timeframes=["1D"],
            start=start,
            end=end,
            capital=req.capital,
            costs=bt.CostsIn(cost_model="zerodha" if req.costs else "none"),
            sizing=bt.SizingIn(sizer="pct_equity", sizer_params={"pct": 100}),
            label=LABEL,
        )
    )
    run_id = out["runs"][0]["run_id"]
    run = res.get_run(run_id)

    bars = ctx.loader.load(info.instrument, D1, None, None)
    ev = evaluate(bars, params)
    lo = pd.Timestamp(start, tz=bars.index.tz) if start else bars.index[0]
    hi = pd.Timestamp(end, tz=bars.index.tz) + pd.Timedelta(days=1) if end else None
    keep = (bars.index >= lo) & (bars.index < hi if hi is not None else True)
    shown, sev = bars[keep], ev[keep]
    if shown.empty:
        raise ServiceError(f"No stored daily bars of {req.symbol} in the chosen years", 422)

    rows = [
        Bar(
            time=t.isoformat(),
            open=_f(b["open"]),
            high=_f(b["high"]),
            low=_f(b["low"]),
            close=_f(b["close"]),
            volume=_f(b["volume"]),
            ema_fast=_f(e["ema_fast"]),
            ema_slow=_f(e["ema_slow"]),
            poc=_f(e["poc"]),
            val=_f(e["val"]),
            vah=_f(e["vah"]),
        )
        for (t, b), (_, e) in zip(shown.iterrows(), sev.iterrows(), strict=True)
    ]
    crosses = [
        Cross(
            time=t.isoformat(),
            close=_f(shown.at[t, "close"]),
            setup_low=_f(e["setup_low"]),
            vol_ratio=_f(e["vol_ratio"]),
            divergence=bool(e["divergence"]),
            vp_level=bool(e["vp_level"]),
            volume=bool(e["volume"]),
            liquid=bool(e["liquid"]),
            go=bool(e["go"]),
        )
        for t, e in sev[sev["cross"]].iterrows()
    ]
    trades = [
        TradeRow(**{k: t.get(k) for k in TradeRow.model_fields})
        for t in clean(res.run_trades(run_id))
    ]
    equity = [EquityRow(**p) for p in res.run_equity(run_id)["points"]]
    notes: list[str] = []
    if not shown["volume"].fillna(0).gt(0).any():
        notes.append(f"{req.symbol} has no stored volume, so the volume checks can never pass.")
    overall = {k: _f(v) for k, v in (run.get("overall") or {}).items() if _is_num(v)}
    return EmaVpCrossResult(
        symbol=req.symbol,
        kind=_kinds().get(req.symbol, ("other", ""))[0],
        run_id=run_id,
        first_day=shown.index[0].date().isoformat(),
        last_day=shown.index[-1].date().isoformat(),
        params=params,
        summary=overall,
        bars=rows,
        crosses=crosses,
        trades=trades,
        equity=equity,
        notes=notes,
    )


def _is_num(v: Any) -> bool:
    return v is None or (isinstance(v, int | float) and not isinstance(v, bool))
