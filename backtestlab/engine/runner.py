"""Strategy runner: drives one strategy over one signal series, bar by bar.

This is the quick-run loop used by ``backtestlab strategy run`` and strategy tests. Rules:

* A signal at the close of bar t fills at the OPEN of bar t+1 (in the traded contract).
* Stops / targets are checked against each bar's range on the signal series, the entry bar
  included. A gap through the level fills at the open; if stop and target are both inside one
  bar the stop wins (conservative). When a derivative is traded, a stop/target exit is priced
  at the contract's close of that bar (its intrabar path is unknown).
* Exit rules' close-of-bar exits fill at the next open; :class:`EndOfDayExit` and option /
  future expiry fill at the bar's close.
* An entry opposite to the open position reverses it; a same-direction entry is ignored.
* No costs or slippage here (the full engine applies the cost / slippage / fill plugins).
* Equity is cash plus the open position marked at the traded contract's close.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, cast

import numpy as np
import pandas as pd

from backtestlab.core.enums import ExitReason, Side, SignalAction
from backtestlab.core.exits import SESSION_LAST, ExitDecision, ExitRule, sorted_rules
from backtestlab.core.interfaces import (
    FrameSet,
    IndicatorRequirement,
    PatternFeed,
    Strategy,
    StrategyContext,
    VisibleEvent,
)
from backtestlab.core.models import Instrument, Position, Signal, Trade
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import AlignmentError, MultiTimeframeFeed, TimeframePlan
from backtestlab.sdk.execution import (
    ContractResolver,
    Execution,
    ExecutionError,
    ExecutionSpec,
    mapper_for,
)

BarsFor = Callable[[Instrument, Timeframe], pd.DataFrame | None]


class RunError(ValueError):
    pass


@dataclass
class RunResult:
    strategy: str
    instrument: str
    timeframe: Timeframe
    execution: ExecutionSpec
    signals: list[Signal] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    equity: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))
    notes: list[str] = field(default_factory=list)
    initial_capital: float = 0.0
    bars: int = 0

    def summary(self) -> dict[str, Any]:
        pnl = [t.net_pnl for t in self.trades]
        wins = [p for p in pnl if p > 0]
        losses = [p for p in pnl if p < 0]
        eq = self.equity
        max_dd = 0.0
        if len(eq):
            peak = eq.cummax()
            max_dd = float(((eq - peak) / peak).min() * 100.0)
        final = float(eq.iloc[-1]) if len(eq) else self.initial_capital
        return {
            "strategy": self.strategy,
            "instrument": self.instrument,
            "timeframe": self.timeframe.value,
            "execution": self.execution.describe(),
            "bars": self.bars,
            "signals": len(self.signals),
            "trades": len(self.trades),
            "wins": len(wins),
            "win_rate_pct": round(100.0 * len(wins) / len(pnl), 2) if pnl else 0.0,
            "net_pnl": round(sum(pnl), 2),
            "profit_factor": round(sum(wins) / -sum(losses), 3) if losses else None,
            "return_pct": round(100.0 * (final / self.initial_capital - 1), 3)
            if self.initial_capital
            else 0.0,
            "max_drawdown_pct": round(max_dd, 3),
            "exit_reasons": _count(t.exit_reason.value for t in self.trades),
        }


def _count(items: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in items:
        out[x] = out.get(x, 0) + 1
    return out


# --------------------------------------------------------------------------- helpers


def merge_requirements(
    reqs: Sequence[IndicatorRequirement],
) -> tuple[IndicatorRequirement, ...]:
    """Drop exact duplicates (same column, indicator, params, timeframe); clash otherwise."""
    seen: dict[tuple[str, Timeframe | None], IndicatorRequirement] = {}
    for r in reqs:
        key = (r.column, r.timeframe)
        prev = seen.get(key)
        if prev is None:
            seen[key] = r
        elif (prev.name, dict(prev.params)) != (r.name, dict(r.params)):
            raise RunError(f"Two indicators want column {r.column!r} with different settings")
    return tuple(seen.values())


def session_last(frame: pd.DataFrame) -> np.ndarray:
    """True on the last bar of each calendar day (intraday frames)."""
    days = pd.DatetimeIndex(frame.index).normalize()
    if len(days) == 0:
        return np.zeros(0, dtype=bool)
    nxt = np.r_[days[1:].asi8, np.iinfo(np.int64).max]
    return np.asarray(days.asi8 != nxt, dtype=bool)


def _pattern_feed(
    strategy: Strategy[Any], feed: MultiTimeframeFeed, plan: TimeframePlan
) -> PatternFeed:
    from backtestlab.patterns.scan import select_detectors

    out: list[VisibleEvent] = []
    for req in strategy.required_patterns():
        tf = req.timeframe or plan.primary
        if tf not in plan.all:
            raise RunError(f"Pattern {req.name!r} wants {tf.value}, which is not in the plan")
        frame = feed.frames[tf]
        dets = select_detectors([req.name], params={req.name: dict(req.params)})
        names = {d.name for d in dets}
        events = [e for d in dets for e in d.detect(frame)]
        if req.name not in names:
            events = [e for e in events if e.pattern == req.name]
        rows = frame.index.get_indexer(pd.DatetimeIndex([e.timestamp for e in events]))
        for row, ev in zip(rows, events, strict=True):
            if row < 0:
                continue
            if tf is plan.primary:
                visible = int(row)
            else:
                visible = int(np.searchsorted(feed.pointers[tf], row, side="left"))
                if visible >= len(feed):
                    continue
            out.append(VisibleEvent(visible, tf, req.name, ev))
    return PatternFeed(out)


@dataclass
class _Open:
    """An open position: on the signal series (levels) and in the traded contract (P&L)."""

    signal_pos: Position
    exec_pos: Position
    execution: Execution
    exec_bars: pd.DataFrame
    stop_reason: ExitReason = ExitReason.STOP_LOSS
    marked: int = -1
    """Last bar whose range was folded into the excursions."""

    @property
    def quantity(self) -> int:
        return self.exec_pos.quantity


# --------------------------------------------------------------------------- runner


def run_strategy(  # noqa: PLR0912, PLR0915 - the bar loop reads best as one function
    strategy: Strategy[Any],
    instrument: Instrument,
    frames: Mapping[Timeframe, pd.DataFrame],
    *,
    timeframe: Timeframe | None = None,
    execution: ExecutionSpec | str | Mapping[str, Any] | None = None,
    resolver: ContractResolver | None = None,
    bars_for: BarsFor | None = None,
    initial_capital: float = 1_000_000.0,
    start: datetime | None = None,
    cache: Any = None,
) -> RunResult:
    """Run ``strategy`` on ``instrument``'s bars.

    ``frames`` holds bars (with ``bar_end``) for the primary timeframe and every confirm
    timeframe; load all history so indicators are warm and pass ``start`` to begin trading.
    ``execution`` overrides the strategy's ``default_execution``; derivative execution needs
    ``resolver`` (contract selection) and ``bars_for`` (the contract's bars).
    """
    plan = TimeframePlan.for_strategy(strategy, timeframe or Timeframe.D1)
    if strategy.primary_timeframe() is None and timeframe is None and plan.primary not in frames:
        raise RunError("Strategy has no fixed timeframe; pass timeframe=")
    spec = ExecutionSpec.parse(execution if execution is not None else strategy.default_execution)
    mapper = mapper_for(spec)
    rules = sorted_rules(tuple(strategy.exits()))
    reqs = merge_requirements(
        [*strategy.required_indicators(), *(r for rule in rules for r in rule.requirements())]
    )
    try:
        feed = MultiTimeframeFeed(plan, frames, reqs, cache)
    except AlignmentError as exc:
        raise RunError(str(exc)) from exc
    primary = feed.primary.copy()
    if plan.primary.is_intraday:
        primary[SESSION_LAST] = session_last(primary)
    feed.frames[plan.primary] = primary
    prepared = strategy.prepare_frames(FrameSet(plan.primary, dict(feed.frames)))
    if not prepared.index.equals(primary.index):
        raise RunError("prepare / prepare_frames must keep the primary bars' index unchanged")
    feed.frames[plan.primary] = prepared
    patterns = _pattern_feed(strategy, feed, plan)

    result = RunResult(
        strategy=strategy.name or type(strategy).__name__,
        instrument=instrument.key,
        timeframe=plan.primary,
        execution=spec,
        initial_capital=initial_capital,
    )
    n = len(prepared)
    if n == 0:
        result.notes.append("no bars")
        return result
    first = 0
    if start is not None:
        first = int(prepared.index.searchsorted(pd.Timestamp(start)))
    first = max(first, strategy.warmup_bars())
    result.bars = max(0, n - first)

    o = prepared["open"].to_numpy(float)
    h = prepared["high"].to_numpy(float)
    lo = prepared["low"].to_numpy(float)
    stamps = pd.DatetimeIndex(prepared.index)

    ctx = feed.context(instrument, 0)
    ctx.pattern_feed = patterns
    ctx.equity = initial_capital
    strategy.on_init(ctx)

    cash = initial_capital
    pos: _Open | None = None
    pending_entry: Signal | None = None
    pending_exit: tuple[ExitReason, str] | None = None
    equity = np.full(n, np.nan)
    contract_bars: dict[str, pd.DataFrame | None] = {}
    trade_no = 0

    def exec_price(op: _Open, i: int, col: str) -> float | None:
        ts = stamps[i]
        if op.exec_bars is prepared:
            return float(cast(Any, prepared[col].iat[i]))
        if ts in op.exec_bars.index:
            return float(cast(Any, op.exec_bars.at[ts, col]))
        return None

    def last_exec_close(op: _Open, i: int) -> float:
        bars = op.exec_bars.loc[: stamps[i]]
        return float(bars["close"].iloc[-1]) if len(bars) else op.exec_pos.entry_price

    def close_position(i: int, price: float | None, reason: ExitReason, note: str = "") -> None:
        nonlocal pos, cash, trade_no
        assert pos is not None
        p = pos
        px = price if price is not None and price > 0 else last_exec_close(p, i)
        ep = p.exec_pos
        mfe_px = ep.max_favorable_price or ep.entry_price
        mae_px = ep.max_adverse_price or ep.entry_price
        trade_no += 1
        trade = Trade(
            trade_id=f"{result.strategy}-{instrument.tradingsymbol}-{trade_no}",
            instrument=p.execution.instrument.key,
            segment=p.execution.instrument.segment,
            timeframe=plan.primary,
            strategy=result.strategy,
            side=ep.side,
            quantity=ep.quantity,
            entry_time=ep.entry_time,
            entry_price=ep.entry_price,
            exit_time=stamps[i].to_pydatetime(),
            exit_price=px,
            mae=max(0.0, -ep.side.sign * (mae_px - ep.entry_price) * ep.quantity),
            mfe=max(0.0, ep.side.sign * (mfe_px - ep.entry_price) * ep.quantity),
            bars_held=ep.bars_held,
            exit_reason=reason,
            tag=note or p.signal_pos.tag,
        )
        cash += trade.gross_pnl
        result.trades.append(trade)
        ctx.trades.append(trade)
        pos = None
        ctx.position, ctx.open_position = 0, None
        strategy.on_trade_closed(ctx, trade)

    def open_position(i: int, sig: Signal) -> None:  # noqa: PLR0912
        nonlocal pos
        side = sig.side
        assert side is not None
        on = stamps[i].date()
        try:
            ex = mapper.map(sig, instrument, o[i], on, resolver)
        except ExecutionError as exc:
            result.notes.append(f"{stamps[i]:%Y-%m-%d %H:%M}: entry skipped: {exc}")
            return
        if ex.instrument.key == instrument.key:
            bars = prepared
        else:
            key = ex.instrument.key
            if key not in contract_bars:
                contract_bars[key] = bars_for(ex.instrument, plan.primary) if bars_for else None
            loaded = contract_bars[key]
            if loaded is None or loaded.empty:
                result.notes.append(
                    f"{stamps[i]:%Y-%m-%d %H:%M}: entry skipped: no {plan.primary.value} bars "
                    f"for {key}"
                )
                return
            bars = loaded
        ts = stamps[i]
        if bars is prepared:
            fill = o[i]
        elif ts in bars.index:
            fill = float(cast(Any, bars.at[ts, "open"]))
        else:
            result.notes.append(
                f"{ts:%Y-%m-%d %H:%M}: entry skipped: {ex.instrument.key} has "
                "no bar at the fill time"
            )
            return
        if ex.instrument.is_derivative:
            qty = ex.lots * ex.instrument.lot_size
        else:
            qty = math.floor(max(cash, 0.0) / fill / ex.instrument.lot_size)
            qty *= ex.instrument.lot_size
        if qty <= 0:
            result.notes.append(f"{ts:%Y-%m-%d %H:%M}: entry skipped: not enough equity")
            return
        # levels on the signal series, from the signal bar's context (ctx is still at i-1)
        ref = o[i]
        stop, target = sig.stop_loss, sig.target
        for rule in rules:
            stop, target = rule.initial(ctx, side, ref, stop, target)
        stop = _sane(stop, side, ref, is_stop=True)
        target = _sane(target, side, ref, is_stop=False)
        when = ts.to_pydatetime()
        sp = Position(
            instrument=instrument.key,
            side=side,
            quantity=qty,
            entry_time=when,
            entry_price=ref,
            stop_loss=stop,
            target=target,
            tag=sig.reason,
        )
        xp = Position(
            instrument=ex.instrument.key,
            side=ex.side,
            quantity=qty,
            entry_time=when,
            entry_price=fill,
            tag=ex.note,
        )
        pos = _Open(sp, xp, ex, bars)
        if ex.note:
            result.notes.append(
                f"{ts:%Y-%m-%d %H:%M}: {sig.action.value} -> "
                f"{ex.instrument.tradingsymbol} {ex.side.value} ({ex.note})"
            )

    for i in range(n):
        live = i >= first
        # ---- fills at the open of bar i (ctx still shows bar i-1's close)
        if pending_exit is not None and pos is not None:
            reason, note = pending_exit
            close_position(i, exec_price(pos, i, "open"), reason, note)
        pending_exit = None
        if pending_entry is not None:
            if pos is None:
                open_position(i, pending_entry)
            pending_entry = None

        # ---- intrabar stop / target on the signal series
        if pos is not None:
            hit = _intrabar(pos.signal_pos, o[i], h[i], lo[i])
            if hit is not None:
                level, reason = hit
                if reason is ExitReason.STOP_LOSS:
                    reason = pos.stop_reason
                px = level if pos.exec_bars is prepared else exec_price(pos, i, "close")
                _mark(pos, i, h, lo, exec_price)
                close_position(i, px, reason)

        # ---- the close of bar i
        feed.advance(ctx, i)
        if pos is not None:
            _mark(pos, i, h, lo, exec_price)
            for rule in rules:
                new = rule.update(ctx, pos.signal_pos)
                if new is not None and _tighter(pos.signal_pos, new):
                    pos.signal_pos = pos.signal_pos.model_copy(update={"stop_loss": new})
                    pos.stop_reason = getattr(rule, "reason", ExitReason.STOP_LOSS)
            ctx.position = pos.signal_pos.side.sign * pos.quantity
            ctx.open_position = pos.signal_pos
            decision = _close_exit(
                rules, ctx=ctx, pos=pos, i=i, day=stamps[i].date(), tf=plan.primary
            )
            if decision is not None:
                if decision.at_close:
                    close_position(i, exec_price(pos, i, "close"), decision.reason, decision.note)
                else:
                    pending_exit = (decision.reason, decision.note)
        else:
            ctx.position, ctx.open_position = 0, None

        mark = cash
        if pos is not None:
            px = exec_price(pos, i, "close") or last_exec_close(pos, i)
            mark += pos.exec_pos.unrealized_pnl(px)
        ctx.equity = mark
        equity[i] = mark

        if live and i < n - 1:
            for sig in strategy.on_bar(ctx) or ():
                result.signals.append(sig)
                if sig.action is SignalAction.EXIT:
                    if pos is not None and pending_exit is None:
                        pending_exit = (ExitReason.SIGNAL, sig.reason)
                    continue
                if pos is None or pending_exit is not None:
                    pending_entry = pending_entry or sig
                elif pos.signal_pos.side is not sig.side:
                    pending_exit = (ExitReason.SIGNAL, f"reverse: {sig.reason}".strip())
                    pending_entry = sig

    if pos is not None:
        close_position(n - 1, exec_price(pos, n - 1, "close"), ExitReason.END_OF_DATA)
        equity[n - 1] = cash
    result.equity = pd.Series(equity[first:], index=stamps[first:], name="equity").dropna()
    return result


def _sane(level: float | None, side: Side, ref: float, *, is_stop: bool) -> float | None:
    """Drop a level on the wrong side of the entry (it would trigger immediately)."""
    if level is None or level <= 0:
        return None
    losing = side.sign * (level - ref) < 0
    return level if losing == is_stop and level != ref else None


def _tighter(p: Position, new: float) -> bool:
    if p.stop_loss is None:
        return True
    return new > p.stop_loss if p.side is Side.LONG else new < p.stop_loss


def _intrabar(p: Position, o: float, h: float, lo: float) -> tuple[float, ExitReason] | None:
    long = p.side is Side.LONG
    if p.stop_loss is not None:
        s = p.stop_loss
        if (long and o <= s) or (not long and o >= s):
            return o, ExitReason.STOP_LOSS
        if (long and lo <= s) or (not long and h >= s):
            return s, ExitReason.STOP_LOSS
    if p.target is not None:
        t = p.target
        if (long and o >= t) or (not long and o <= t):
            return o, ExitReason.TAKE_PROFIT
        if (long and h >= t) or (not long and lo <= t):
            return t, ExitReason.TAKE_PROFIT
    return None


def _mark(pos: _Open, i: int, h: np.ndarray, lo: np.ndarray, exec_price: Any) -> None:
    """Fold bar ``i`` into the positions' excursions and bar counts (once per bar)."""
    if pos.marked == i:
        return
    pos.marked = i
    pos.signal_pos = pos.signal_pos.on_bar(float(h[i]), float(lo[i]))
    eh, el = exec_price(pos, i, "high"), exec_price(pos, i, "low")
    if eh is not None and el is not None:
        pos.exec_pos = pos.exec_pos.on_bar(eh, el)
    else:
        pos.exec_pos = pos.exec_pos.model_copy(update={"bars_held": pos.exec_pos.bars_held + 1})


def _close_exit(
    rules: Sequence[ExitRule],
    *,
    ctx: StrategyContext,
    pos: _Open,
    i: int,
    day: date,
    tf: Timeframe,
) -> ExitDecision | None:
    expiry = pos.execution.instrument.expiry
    if expiry is not None and day >= expiry:
        last = True
        if tf.is_intraday:
            try:
                last = bool(ctx.bar.value(SESSION_LAST))
            except KeyError:
                last = True
        if last:
            return ExitDecision(ExitReason.EXPIRY, at_close=True, note=f"expiry {expiry}")
    decisions = [d for rule in rules if (d := rule.check(ctx, pos.signal_pos)) is not None]
    # an exit at this bar's close (end of day) beats one at the next open
    return next((d for d in decisions if d.at_close), decisions[0] if decisions else None)


__all__ = ["RunError", "RunResult", "merge_requirements", "run_strategy", "session_last"]
