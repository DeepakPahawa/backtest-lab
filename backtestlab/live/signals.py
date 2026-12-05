"""Evaluate a rule strategy's ``entry_long`` on *today's* still-forming daily candle.

The backtest loops never act on the last bar, so live evaluation does what the pool simulation
does (``services/pool_sim.py``): compute the strategy's rule columns over the whole history and
read the last row. Today's bar is built from the live quote (open / high / low / LTP as close)
and appended to the stored daily history, which must be complete up to the previous session -
a stale history would make the EMA and RSI wrong, so it refuses instead of guessing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import pandas as pd

from backtestlab.core import registry
from backtestlab.core.interfaces import FrameSet
from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import TradingCalendar
from backtestlab.live.broker import Quote
from backtestlab.sdk.rules import COLUMNS, RuleStrategy

D1 = Timeframe.D1


class StrategyNotLiveableError(ValueError):
    pass


@dataclass(frozen=True)
class SignalResult:
    symbol: str
    fired: bool
    price: float | None
    error: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


def load_strategy(name: str, params: dict[str, Any] | None = None) -> RuleStrategy:
    try:
        strategy = registry.strategies.create(name, params or {})
    except registry.UnknownPluginError as exc:
        raise StrategyNotLiveableError(str(exc)) from exc
    if not isinstance(strategy, RuleStrategy) or "entry_long" not in strategy.conditions:
        raise StrategyNotLiveableError(f"{name} is not a rule strategy with an entry_long rule")
    if (strategy.primary_timeframe() or D1) is not D1:
        raise StrategyNotLiveableError(
            f"{name} is not a daily (1D) strategy; live mode runs 1D only"
        )
    return strategy


def previous_session(calendar: TradingCalendar, today: date) -> date:
    days = calendar.sessions(today - timedelta(days=20), today - timedelta(days=1))
    if not days:
        raise ValueError(f"no trading session in the 20 days before {today}")
    return days[-1]


def with_today(history: pd.DataFrame, quote: Quote, today: date) -> pd.DataFrame:
    """``history`` (bars before today) plus a bar for today from the live quote."""
    last_ts = history.index[-1]
    ts = pd.Timestamp(today, tz=IST).as_unit(pd.DatetimeIndex(history.index).unit)
    row = history.iloc[-1].copy()
    row["open"], row["high"], row["low"] = quote.open, quote.high, quote.low
    row["close"] = quote.last_price
    row["volume"] = quote.volume
    shift = ts - last_ts
    for col in ("bar_start", "bar_end"):
        if col in row.index and pd.notna(row[col]):
            row[col] = row[col] + shift
    today_bar = pd.DataFrame([row], index=pd.DatetimeIndex([ts], name=history.index.name))
    out = pd.concat([history, today_bar.astype(history.dtypes.to_dict())])
    out.attrs = dict(history.attrs)
    return out


def evaluate_symbol(
    strategy: RuleStrategy,
    bars: pd.DataFrame,
    quote: Quote,
    *,
    today: date,
    calendar: TradingCalendar,
) -> SignalResult:
    sym = quote.symbol
    history = bars[pd.DatetimeIndex(bars.index).date < today]
    if history.empty:
        return SignalResult(sym, False, quote.last_price, "no daily history before today")
    last = history.index[-1].date()
    expected = previous_session(calendar, today)
    if last < expected:
        return SignalResult(
            sym,
            False,
            quote.last_price,
            f"daily history is stale (last bar {last}, expected {expected}); run a data update",
        )
    frame = with_today(history, quote, today)
    prepared = strategy.prepare_frames(FrameSet(D1, {D1: frame}))
    fired = bool(prepared[COLUMNS["entry_long"]].fillna(False).iloc[-1])
    detail = {
        "bars": len(frame),
        "last_history_bar": last.isoformat(),
        "today": {
            "open": quote.open,
            "high": quote.high,
            "low": quote.low,
            "ltp": quote.last_price,
        },
    }
    return SignalResult(sym, fired, quote.last_price, None, detail)


def evaluate_signals(
    strategy: RuleStrategy,
    symbols: list[str],
    exchange: str,
    quotes: dict[str, Quote],
    *,
    ctx: Any,
    today: date,
) -> list[SignalResult]:
    """One verdict per symbol. ``ctx`` is the data context (``store``, ``loader``,
    ``calendar``) the CLI and services use."""
    out: list[SignalResult] = []
    for sym in symbols:
        quote = quotes.get(sym)
        if quote is None:
            out.append(SignalResult(sym, False, None, "no live quote (check the symbol)"))
            continue
        info = ctx.store.series_info(f"{exchange}:{sym}", D1)
        if info is None:
            out.append(
                SignalResult(sym, False, quote.last_price, "no stored daily history; fetch it")
            )
            continue
        try:
            bars = ctx.loader.load(info.instrument, D1)
            out.append(evaluate_symbol(strategy, bars, quote, today=today, calendar=ctx.calendar))
        except Exception as exc:  # one bad series must not hide the others
            out.append(SignalResult(sym, False, quote.last_price, f"{type(exc).__name__}: {exc}"))
    return out
