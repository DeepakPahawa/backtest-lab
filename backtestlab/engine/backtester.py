"""Backtest engine: a bar-by-bar broker simulation with costs, slippage, sizing, F&O rules
and portfolios.

    from backtestlab.engine.backtester import Backtester, EngineConfig

    bt = Backtester(EngineConfig(initial_capital=1_000_000))
    result = bt.run(strategy, {"NSE:TCS": (tcs, {Timeframe.D1: bars})}, timeframe=Timeframe.D1)
    result.trades_frame()     # every trade with both legs' charges, ready to reconcile

The loop (correctness first; see ``docs/engine.md``) at each timestamp, across every symbol:

1. **Open**: pending exits fill (fill model, slippage, charges), then pending entries, ranked
   when they compete for portfolio slots. A signal from bar t never fills before bar t+1
   (``next_open``) or bar t's close (``same_close``). LIMIT / STOP entries fill if touched.
2. **Intrabar**: stops / targets on the signal series. A gap through a level fills at the
   open; when stop and target are both inside one bar ``intrabar`` decides (default
   ``stop_first``, the pessimistic choice).
3. **Close**: higher timeframes advance, trailing stops update, expiry / rollover and
   intraday square-offs happen at the close, exit rules decide, equity is marked, then the
   strategy's ``on_bar`` runs on the closed bar.

Accounting: ``cash`` is initial capital plus realised gross P&L minus all charges paid;
equity is cash plus open positions' unrealised gross P&L. Capital in use is the cost of long
cash / bought-option positions and the margin of futures, written options and intraday
shorts; ``free = cash + open losses - capital in use`` limits new entries.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal, cast

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from backtestlab.core import registry
from backtestlab.core.bars import BarRow
from backtestlab.core.enums import (
    ExitReason,
    OptionType,
    OrderSide,
    OrderType,
    Product,
    Segment,
    Side,
    SignalAction,
)
from backtestlab.core.exits import (
    SESSION_LAST,
    ExitDecision,
    ExitRule,
    NextOpenExit,
    sorted_rules,
)
from backtestlab.core.interfaces import (
    CostModel,
    FillModel,
    FrameSet,
    OutcomeClassifier,
    PositionSizer,
    SlippageModel,
    Strategy,
    StrategyContext,
)
from backtestlab.core.models import CostBreakdown, Fill, Instrument, Order, Position, Signal, Trade
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.mtf import AlignmentError, MultiTimeframeFeed, TimeframePlan
from backtestlab.engine.runner import (
    BarsFor,
    RunError,
    _pattern_feed,
    _sane,
    _tighter,
    merge_requirements,
    session_last,
)
from backtestlab.sdk.execution import (
    ContractResolver,
    Execution,
    ExecutionError,
    ExecutionSpec,
    mapper_for,
)

IntrabarRule = Literal["stop_first", "target_first", "nearest_open"]
OPTION_DELTA = 0.5
"""Delta assumed when turning a signal-series stop distance into option premium risk."""


# --------------------------------------------------------------------------- config


class MarginConfig(BaseModel):
    """Approximate margins (SPAN + exposure stand-in), as % of notional."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    futures_pct: float = Field(default=15.0, gt=0, le=100)
    short_option_pct: float = Field(
        default=15.0, gt=0, le=100, description="% of underlying notional to write an option"
    )
    equity_intraday_short_pct: float = Field(default=20.0, gt=0, le=100)


class EngineConfig(BaseModel):
    """Everything that shapes a backtest besides the strategy and the data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    initial_capital: float = Field(default=1_000_000.0, gt=0)
    fill_model: str = "next_open"
    fill_params: dict[str, JsonValue] = Field(default_factory=dict)
    cost_model: str = "zerodha"
    cost_params: dict[str, JsonValue] = Field(default_factory=dict)
    slippage_model: str = "none"
    slippage_params: dict[str, JsonValue] = Field(default_factory=dict)
    sizer: str | None = None
    """``None``: ``pct_equity`` (100%) for cash equity, ``lots`` for F&O."""
    sizer_params: dict[str, JsonValue] = Field(default_factory=dict)
    outcome_classifier: str = "net_pnl"
    outcome_params: dict[str, JsonValue] = Field(default_factory=dict)
    intrabar: IntrabarRule = "stop_first"
    """Stop and target both inside one bar: stop first (pessimistic), target first, or
    whichever level is nearer the bar's open."""
    equity_shorts: Literal["intraday", "overnight", "never"] = "intraday"
    """Cash-equity shorts: square off by the session's close (intraday, the default: delivery
    cannot be shorted overnight), allow overnight (e.g. via SLB), or refuse."""
    equity_product: Literal["auto", "delivery", "intraday"] = "auto"
    """Charge profile for cash equity. ``auto``: shorts are MIS; a long opened and closed on
    the same day is MIS, otherwise CNC (delivery). ``intraday`` longs are squared off at the
    session close too."""
    margin: MarginConfig = Field(default_factory=MarginConfig)
    roll_futures: bool = True
    """With ``future`` execution, roll into the next contract on the roll date instead of
    exiting at expiry."""
    mode: Literal["isolated", "portfolio"] = "isolated"
    max_positions: int | None = Field(default=None, ge=1)
    """Portfolio mode: most positions open at once (``None``: no limit)."""
    per_symbol_cap_pct: float = Field(default=100.0, gt=0, le=100)
    """Most capital one position may use, as % of equity."""
    rank_by: str = "strength"
    """Ranks entries competing for slots: ``strength`` or a column of the prepared bars."""
    rank_ascending: bool = False
    workers: int = Field(default=1, ge=1)
    """Isolated mode: processes to run symbols in (results keep the input order)."""

    def describe(self) -> str:
        return (
            f"fill {self.fill_model}, costs {self.cost_model}, slippage {self.slippage_model}, "
            f"sizer {self.sizer or 'default'}, intrabar {self.intrabar}"
        )


@dataclass
class Plugins:
    fill: FillModel[Any]
    costs: CostModel[Any]
    slippage: SlippageModel[Any]
    sizer: PositionSizer[Any] | None
    outcome: OutcomeClassifier[Any]
    default_cash_sizer: PositionSizer[Any]
    default_fno_sizer: PositionSizer[Any]

    @classmethod
    def build(cls, cfg: EngineConfig) -> Plugins:
        return cls(
            fill=registry.fill_models.create(cfg.fill_model, cfg.fill_params),
            costs=registry.cost_models.create(cfg.cost_model, cfg.cost_params),
            slippage=registry.slippage_models.create(cfg.slippage_model, cfg.slippage_params),
            sizer=registry.sizers.create(cfg.sizer, cfg.sizer_params) if cfg.sizer else None,
            outcome=registry.outcome_classifiers.create(cfg.outcome_classifier, cfg.outcome_params),
            default_cash_sizer=registry.sizers.create("pct_equity", {"pct": 100.0}),
            default_fno_sizer=registry.sizers.create("lots"),
        )

    def sizer_for(self, instrument: Instrument) -> PositionSizer[Any]:
        if self.sizer is not None:
            return self.sizer
        return self.default_fno_sizer if instrument.is_derivative else self.default_cash_sizer


# --------------------------------------------------------------------------- results


@dataclass
class BacktestResult:
    strategy: str
    timeframe: Timeframe
    mode: str
    config: EngineConfig
    execution: ExecutionSpec
    symbols: list[str] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    equity: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))
    notes: list[str] = field(default_factory=list)
    bars: int = 0
    per_symbol: dict[str, BacktestResult] = field(default_factory=dict)
    """Isolated mode: each symbol's own result."""
    fast_path: bool = False

    @property
    def initial_capital(self) -> float:
        n = len(self.per_symbol) if self.per_symbol else 1
        return self.config.initial_capital * n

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
        costs = CostBreakdown()
        for t in self.trades:
            costs = costs + t.costs
        reasons: dict[str, int] = {}
        for t in self.trades:
            reasons[t.exit_reason.value] = reasons.get(t.exit_reason.value, 0) + 1
        return {
            "strategy": self.strategy,
            "mode": self.mode,
            "symbols": len(self.symbols),
            "timeframe": self.timeframe.value,
            "execution": self.execution.describe(),
            "engine": self.config.describe(),
            "bars": self.bars,
            "signals": len(self.signals),
            "trades": len(self.trades),
            "wins": len(wins),
            "win_rate_pct": round(100.0 * len(wins) / len(pnl), 2) if pnl else 0.0,
            "gross_pnl": round(sum(t.gross_pnl for t in self.trades), 2),
            "charges": round(costs.charges, 2),
            "slippage": round(costs.slippage, 2),
            "net_pnl": round(sum(pnl), 2),
            "profit_factor": round(sum(wins) / -sum(losses), 3) if losses else None,
            "initial_capital": round(self.initial_capital, 2),
            "final_equity": round(final, 2),
            "return_pct": round(100.0 * (final / self.initial_capital - 1), 3),
            "max_drawdown_pct": round(max_dd, 3),
            "exit_reasons": reasons,
        }

    def trades_frame(self) -> pd.DataFrame:
        """One row per trade with entry / exit charges split out (for CSV and reconciling)."""
        rows = []
        for t in self.trades:
            exit_costs = _minus(t.costs, t.entry_costs)
            row: dict[str, Any] = {
                "trade_id": t.trade_id,
                "instrument": t.instrument,
                "side": t.side.value,
                "product": t.product.value if t.product else "",
                "qty": t.quantity,
                "entry_time": t.entry_time,
                "entry_price": t.entry_price,
                "exit_time": t.exit_time,
                "exit_price": t.exit_price,
                "exit_reason": t.exit_reason.value,
                "bars_held": t.bars_held,
                "gross_pnl": round(t.gross_pnl, 2),
            }
            for leg, c in (("entry", t.entry_costs), ("exit", exit_costs)):
                for f in CostBreakdown.model_fields:
                    row[f"{leg}_{f}"] = round(getattr(c, f), 2)
            row["costs"] = round(t.costs.total, 2)
            row["net_pnl"] = round(t.net_pnl, 2)
            row["outcome"] = t.outcome.value if t.outcome else ""
            row["tag"] = t.tag
            rows.append(row)
        return pd.DataFrame(rows)


def _minus(a: CostBreakdown, b: CostBreakdown) -> CostBreakdown:
    return CostBreakdown(
        **{f: max(0.0, round(getattr(a, f) - getattr(b, f), 6)) for f in CostBreakdown.model_fields}
    )


# --------------------------------------------------------------------------- data per symbol


class _Series:
    """OHLC arrays of one bar frame with a timestamp -> row map."""

    def __init__(self, frame: pd.DataFrame) -> None:
        self.frame = frame
        self.stamps = pd.DatetimeIndex(frame.index)
        self.o = frame["open"].to_numpy(float)
        self.h = frame["high"].to_numpy(float)
        self.lo = frame["low"].to_numpy(float)
        self.c = frame["close"].to_numpy(float)
        self.row_of: dict[int, int] = {
            int(v): k for k, v in enumerate(self.stamps.as_unit("ns").asi8)
        }
        self._atr: dict[int, np.ndarray] = {}

    def at(self, ts: pd.Timestamp) -> int | None:
        return self.row_of.get(int(ts.as_unit("ns").value))

    def last_before_or_at(self, ts: pd.Timestamp) -> int | None:
        j = int(self.stamps.searchsorted(ts, side="right")) - 1
        return j if j >= 0 else None

    def bar(self, j: int) -> BarRow:
        return BarRow(
            timestamp=self.stamps[j].to_pydatetime(),
            open=float(self.o[j]),
            high=float(self.h[j]),
            low=float(self.lo[j]),
            close=float(self.c[j]),
            volume=0.0,
        )

    def atr_before(self, j: int, length: int) -> float | None:
        """ATR of the last bar closed before bar ``j`` (``None`` in warm-up)."""
        if length <= 0 or j <= 0:
            return None
        if length not in self._atr:
            ind = registry.indicators.create("atr", {"length": length})
            self._atr[length] = np.asarray(ind.compute(self.frame), dtype=float)
        v = float(self._atr[length][j - 1])
        return None if math.isnan(v) else v


@dataclass
class _Pending:
    signal: Signal
    remaining: int
    signal_row: int


@dataclass
class _Open:
    """An open position: levels on the signal series, P&L in the traded contract."""

    signal_pos: Position
    exec_pos: Position
    execution: Execution
    series: _Series
    product: Product
    used_capital: float
    entry_costs: CostBreakdown
    entry_day: date
    square_off: bool = False
    """MIS: closed at the close of the session it was opened in."""
    roll_on: date | None = None
    stop_reason: ExitReason = ExitReason.STOP_LOSS
    marked: int = -1
    initial_risk: float | None = None
    signal_metadata: dict[str, JsonValue] = field(default_factory=dict)

    @property
    def quantity(self) -> int:
        return self.exec_pos.quantity


class SymbolBook:
    """One signal series in a run: prepared bars, strategy context, orders and position."""

    def __init__(
        self,
        strategy: Strategy[Any],
        instrument: Instrument,
        frames: Mapping[Timeframe, pd.DataFrame],
        *,
        timeframe: Timeframe | None,
        execution: ExecutionSpec,
        start: datetime | None = None,
        cache: Any = None,
        order: int = 0,
    ) -> None:
        self.strategy = strategy
        self.instrument = instrument
        self.order = order
        self.plan = TimeframePlan.for_strategy(strategy, timeframe or Timeframe.D1)
        if (
            strategy.primary_timeframe() is None
            and timeframe is None
            and self.plan.primary not in frames
        ):
            raise RunError("Strategy has no fixed timeframe; pass timeframe=")
        self.spec = execution
        self.mapper = mapper_for(execution)
        self.rules: list[ExitRule] = sorted_rules(tuple(strategy.exits()))
        reqs = merge_requirements(
            [
                *strategy.required_indicators(),
                *(r for rule in self.rules for r in rule.requirements()),
            ]
        )
        try:
            feed = MultiTimeframeFeed(self.plan, frames, reqs, cache)
        except AlignmentError as exc:
            raise RunError(f"{instrument.key}: {exc}") from exc
        primary = feed.primary.copy()
        if self.plan.primary.is_intraday:
            primary[SESSION_LAST] = session_last(primary)
        feed.frames[self.plan.primary] = primary
        prepared = strategy.prepare_frames(FrameSet(self.plan.primary, dict(feed.frames)))
        if not prepared.index.equals(primary.index):
            raise RunError("prepare / prepare_frames must keep the primary bars' index unchanged")
        feed.frames[self.plan.primary] = prepared
        self.feed = feed
        self.prepared = prepared
        self.series = _Series(prepared)
        self.patterns = _pattern_feed(strategy, feed, self.plan)
        self.n = len(prepared)
        first = 0
        if start is not None:
            first = int(prepared.index.searchsorted(pd.Timestamp(start)))
        self.first = max(first, strategy.warmup_bars())
        self.session_last = (
            prepared[SESSION_LAST].to_numpy(bool)
            if SESSION_LAST in prepared.columns
            else np.ones(self.n, dtype=bool)
        )
        self.ctx: StrategyContext = (
            feed.context(instrument, 0)
            if self.n
            else StrategyContext(instrument=instrument, timeframe=self.plan.primary)
        )
        self.ctx.pattern_feed = self.patterns
        self.pos: _Open | None = None
        self.pending_entry: _Pending | None = None
        self.pending_exit: tuple[ExitReason, str] | None = None
        self.contract_series: dict[str, _Series | None] = {}
        self.trade_no = 0
        self.i = -1
        """Row of the last bar processed."""

    @property
    def key(self) -> str:
        return self.instrument.key

    def live(self, i: int) -> bool:
        return i >= self.first

    def rank_value(self, p: _Pending, cfg: EngineConfig) -> float:
        if cfg.rank_by == "strength":
            v = p.signal.strength
        else:
            if cfg.rank_by not in self.prepared.columns:
                raise RunError(f"rank_by column {cfg.rank_by!r} is not in the prepared bars")
            v = float(cast(Any, self.prepared[cfg.rank_by].iat[p.signal_row]))
            if math.isnan(v):
                v = -math.inf if not cfg.rank_ascending else math.inf
        return v if cfg.rank_ascending else -v


# --------------------------------------------------------------------------- broker


class Broker:
    """Account, fills, charges and position bookkeeping shared by every symbol of a run."""

    def __init__(
        self,
        cfg: EngineConfig,
        plugins: Plugins,
        result: BacktestResult,
        *,
        resolver: ContractResolver | None = None,
        bars_for: BarsFor | None = None,
    ) -> None:
        self.cfg = cfg
        self.p = plugins
        self.result = result
        self.resolver = resolver
        self.bars_for = bars_for
        self.cash = cfg.initial_capital
        self.books: list[SymbolBook] = []
        self._equity = cfg.initial_capital

    # ---- account

    def open_positions(self) -> list[_Open]:
        return [b.pos for b in self.books if b.pos is not None]

    def mark_price(self, pos: _Open, ts: pd.Timestamp) -> float:
        j = pos.series.last_before_or_at(ts)
        return float(pos.series.c[j]) if j is not None else pos.exec_pos.entry_price

    def equity(self, ts: pd.Timestamp) -> float:
        eq = self.cash
        for pos in self.open_positions():
            eq += pos.exec_pos.unrealized_pnl(self.mark_price(pos, ts))
        self._equity = eq
        return eq

    def free_capital(self, ts: pd.Timestamp) -> float:
        free = self.cash
        for pos in self.open_positions():
            free += min(0.0, pos.exec_pos.unrealized_pnl(self.mark_price(pos, ts)))
            free -= pos.used_capital
        return free

    def note(self, ts: pd.Timestamp, text: str) -> None:
        self.result.notes.append(f"{ts:%Y-%m-%d %H:%M}: {text}")

    # ---- pricing helpers

    def unit_capital(
        self, instrument: Instrument, side: Side, price: float, spot: float, product: Product
    ) -> float:
        m = self.cfg.margin
        if instrument.segment is Segment.FUTURES:
            return price * m.futures_pct / 100.0
        if instrument.segment is Segment.OPTIONS:
            return price if side is Side.LONG else spot * m.short_option_pct / 100.0
        if side is Side.SHORT:
            return price * m.equity_intraday_short_pct / 100.0
        return price

    def slip(  # noqa: PLR0917
        self, price: float, side: OrderSide, qty: int, series: _Series, j: int, inst: Instrument
    ) -> float:
        length = int(getattr(self.p.slippage, "needs_atr", 0) or 0)
        atr = series.atr_before(j, length) if length else None
        slipped = self.p.slippage.apply(price, side, qty, series.bar(j), inst, atr=atr)
        return max(float(slipped), 0.01)

    def leg_costs(  # noqa: PLR0917
        self,
        inst: Instrument,
        side: OrderSide,
        qty: int,
        ref: float,
        slipped: float,
        when: datetime,
        *,
        is_entry: bool,
        product: Product,
        settlement: bool = False,
    ) -> CostBreakdown:
        fill_px = slipped if slipped > 0 else ref
        if fill_px <= 0 or qty <= 0:
            return CostBreakdown()
        fill = Fill(
            order_id="sim",
            timestamp=when,
            instrument=inst.key,
            side=side,
            quantity=qty,
            price=fill_px,
        )
        c = self.p.costs.costs(
            fill, inst, is_entry=is_entry, product=product, settlement=settlement
        )
        slip = round(abs(slipped - ref) * qty, 2) if not settlement else 0.0
        return c.model_copy(update={"slippage": c.slippage + slip})

    def product_for(self, inst: Instrument, side: Side) -> Product:
        if inst.is_derivative:
            return Product.NRML
        mode = self.cfg.equity_product
        if mode == "intraday":
            return Product.MIS
        if side is Side.SHORT and self.cfg.equity_shorts == "intraday":
            return Product.MIS
        return Product.CNC

    # ---- contracts

    def contract_series(self, book: SymbolBook, inst: Instrument) -> _Series | None:
        if inst.key == book.instrument.key:
            return book.series
        if inst.key not in book.contract_series:
            loaded = self.bars_for(inst, book.plan.primary) if self.bars_for else None
            book.contract_series[inst.key] = (
                None if loaded is None or loaded.empty else _Series(loaded)
            )
        return book.contract_series[inst.key]

    # ---- entries

    def try_enter(  # noqa: PLR0911, PLR0912, PLR0915
        self, book: SymbolBook, i: int, pend: _Pending, *, at_close: bool
    ) -> bool | None:
        """Fill ``pend`` on bar ``i``. True: filled; False: not touched (still working);
        None: refused (dropped, with a note)."""
        sig = pend.signal
        side = sig.side
        assert side is not None
        s = book.series
        ts = s.stamps[i]
        # where the signal series trades for this order
        if sig.order_type is OrderType.MARKET:
            ref_signal = float(s.c[i] if at_close else s.o[i])
            touched_mid_bar = False
        else:
            probe = Order(
                order_id="probe",
                created_at=sig.timestamp,
                instrument=book.key,
                side=side.entry_order_side,
                quantity=1,
                order_type=sig.order_type,
                limit_price=sig.price if sig.order_type is OrderType.LIMIT else None,
                stop_price=sig.price if sig.order_type is OrderType.STOP else None,
            )
            got = self.p.fill.fill(probe, s.bar(i), book.instrument)
            if got is None:
                return False
            ref_signal = got.price
            touched_mid_bar = True
        try:
            ex = book.mapper.map(sig, book.instrument, ref_signal, ts.date(), self.resolver)
        except ExecutionError as exc:
            self.note(ts, f"{book.key} entry skipped: {exc}")
            return None
        inst = ex.instrument
        if inst.expiry is not None and ts.date() > inst.expiry:
            self.note(ts, f"{book.key} entry skipped: {inst.key} expired on {inst.expiry}")
            return None
        if not inst.is_tradable:
            self.note(ts, f"{book.key} entry skipped: {inst.key} is an index, not tradable")
            return None
        square_off = False
        if inst.segment is Segment.EQUITY and ex.side is Side.SHORT:
            rule = self.cfg.equity_shorts
            if rule == "never":
                self.note(ts, f"{book.key} short skipped: equity_shorts=never")
                return None
            if rule == "intraday":
                if book.plan.primary in (Timeframe.W1, Timeframe.MN1):
                    self.note(
                        ts,
                        f"{book.key} short skipped: cash equity cannot be shorted overnight and "
                        f"a {book.plan.primary.value} bar spans many sessions",
                    )
                    return None
                square_off = True
        product = self.product_for(inst, ex.side)
        if product is Product.MIS:
            square_off = True
        series = self.contract_series(book, inst)
        if series is None:
            self.note(
                ts, f"{book.key} entry skipped: no {book.plan.primary.value} bars for {inst.key}"
            )
            return None
        j = series.at(ts)
        if j is None:
            self.note(ts, f"{book.key} entry skipped: {inst.key} has no bar at the fill time")
            return None
        if series is s:
            ref = ref_signal
        elif touched_mid_bar:
            ref = float(series.c[j])  # the contract's path inside the bar is unknown
        else:
            ref = float(series.c[j] if at_close else series.o[j])
        # levels on the signal series, from the context at decision time
        stop, target = sig.stop_loss, sig.target
        for r in book.rules:
            stop, target = r.initial(book.ctx, side, ref_signal, stop, target)
        stop = _sane(stop, side, ref_signal, is_stop=True)
        target = _sane(target, side, ref_signal, is_stop=False)
        # sizing
        order_side = ex.side.entry_order_side
        slipped = self.slip(ref, order_side, 1, series, j, inst)
        unit_cap = self.unit_capital(inst, ex.side, slipped, ref_signal, product)
        stop_dist = None
        if stop is not None:
            stop_dist = abs(ref_signal - stop)
            if inst.segment is Segment.OPTIONS:
                stop_dist *= OPTION_DELTA
        equity = self._equity
        qty = self.p.sizer_for(inst).size(
            sig,
            slipped,
            equity,
            inst,
            unit_capital=unit_cap,
            stop_distance=stop_dist,
            lots=ex.lots,
        )
        cap = equity * self.cfg.per_symbol_cap_pct / 100.0
        if unit_cap > 0:
            qty = min(qty, _lots_floor(cap / unit_cap, inst))
        free = self.free_capital(ts)
        if unit_cap > 0:
            qty = min(qty, _lots_floor(free / unit_cap, inst))
        when = ts.to_pydatetime()
        costs = CostBreakdown()
        while qty > 0:
            slipped = self.slip(ref, order_side, qty, series, j, inst)
            costs = self.leg_costs(
                inst, order_side, qty, ref, slipped, when, is_entry=True, product=product
            )
            if (
                qty * self.unit_capital(inst, ex.side, slipped, ref_signal, product) + (costs.total)
                <= free + 1e-9
            ):
                break
            qty -= inst.lot_size
        if qty <= 0:
            self.note(ts, f"{book.key} entry skipped: not enough free capital")
            return None
        used = qty * self.unit_capital(inst, ex.side, slipped, ref_signal, product)
        sp = Position(
            instrument=book.key,
            side=side,
            quantity=qty,
            entry_time=when,
            entry_price=ref_signal,
            stop_loss=stop,
            target=target,
            tag=sig.reason,
        )
        xp = Position(
            instrument=inst.key,
            side=ex.side,
            quantity=qty,
            entry_time=when,
            entry_price=ref,
            entry_costs=costs,
            tag=ex.note,
        )
        roll_on = None
        if inst.segment is Segment.FUTURES and book.spec.type == "future" and self.cfg.roll_futures:
            from backtestlab.data.derivatives import RollPolicy, next_roll

            roll_on = next_roll(
                inst, RollPolicy(days_before_expiry=book.spec.roll_days_before_expiry)
            )
        book.pos = _Open(
            sp,
            xp,
            ex,
            series,
            product,
            used,
            costs,
            ts.date(),
            square_off,
            roll_on,
            initial_risk=stop_dist * qty if stop_dist else None,
            signal_metadata=dict(sig.metadata),
        )
        self.cash -= costs.total
        if ex.note:
            self.note(ts, f"{sig.action.value} -> {inst.tradingsymbol} {ex.side.value} ({ex.note})")
        return True

    # ---- exits

    def close(
        self,
        book: SymbolBook,
        i: int,
        ref: float | None,
        reason: ExitReason,
        note: str = "",
        *,
        settlement: bool = False,
        keep_signal: bool = False,
    ) -> Trade:
        pos = book.pos
        assert pos is not None
        s = book.series
        ts = s.stamps[i]
        j = pos.series.at(ts)
        if ref is None or ref < 0:
            ref = self.mark_price(pos, ts)
        if j is None:
            j = pos.series.last_before_or_at(ts) or 0
        ep = pos.exec_pos
        side = ep.side.exit_order_side
        slipped = (
            ref
            if settlement or ref <= 0
            else self.slip(ref, side, ep.quantity, pos.series, j, pos.execution.instrument)
        )
        when = ts.to_pydatetime()
        inst = pos.execution.instrument
        product = pos.product
        entry_costs = pos.entry_costs
        if (
            self.cfg.equity_product == "auto"
            and inst.segment is Segment.EQUITY
            and product is Product.CNC
            and ts.date() == pos.entry_day
            and reason is not ExitReason.END_OF_DATA
        ):
            # same-day round trip: both legs are intraday (MIS)
            product = Product.MIS
            entry_slipped = ep.entry_price + (
                ep.entry_costs.slippage / ep.quantity * ep.side.entry_order_side.sign
            )
            new_entry = self.leg_costs(
                inst,
                ep.side.entry_order_side,
                ep.quantity,
                ep.entry_price,
                entry_slipped,
                ep.entry_time,
                is_entry=True,
                product=product,
            )
            self.cash += entry_costs.total - new_entry.total
            entry_costs = new_entry
        exit_costs = self.leg_costs(
            inst,
            side,
            ep.quantity,
            ref,
            slipped,
            when,
            is_entry=False,
            product=product,
            settlement=settlement,
        )
        mfe_px = ep.max_favorable_price or ep.entry_price
        mae_px = ep.max_adverse_price or ep.entry_price
        book.trade_no += 1
        trade = Trade(
            trade_id=f"{self.result.strategy}-{book.instrument.tradingsymbol}-{book.trade_no}",
            instrument=inst.key,
            segment=inst.segment,
            timeframe=book.plan.primary,
            strategy=self.result.strategy,
            side=ep.side,
            quantity=ep.quantity,
            entry_time=ep.entry_time,
            entry_price=ep.entry_price,
            exit_time=when,
            exit_price=max(ref, 0.0),
            costs=entry_costs + exit_costs,
            entry_costs=entry_costs,
            product=product,
            mae=max(0.0, -ep.side.sign * (mae_px - ep.entry_price) * ep.quantity),
            mfe=max(0.0, ep.side.sign * (mfe_px - ep.entry_price) * ep.quantity),
            bars_held=ep.bars_held,
            exit_reason=reason,
            tag=note or pos.signal_pos.tag,
            signal_key=book.key,
            initial_risk=pos.initial_risk,
            signal_metadata=pos.signal_metadata,
        )
        trade = self.p.outcome.apply(trade)
        self.cash += trade.gross_pnl - exit_costs.total
        self.result.trades.append(trade)
        if not keep_signal:
            book.pos = None
            book.ctx.position, book.ctx.open_position = 0, None
            book.ctx.trades.append(trade)
            book.strategy.on_trade_closed(book.ctx, trade)
        return trade

    def roll(self, book: SymbolBook, i: int) -> None:
        """Close the futures leg at this bar's close and reopen the next contract there."""
        pos = book.pos
        assert pos is not None
        ts = book.series.stamps[i]
        old = pos.execution.instrument
        j = pos.series.at(ts)
        px = float(pos.series.c[j]) if j is not None else self.mark_price(pos, ts)
        lots = pos.quantity // old.lot_size
        self.close(book, i, px, ExitReason.ROLLOVER, f"roll {old.tradingsymbol}", keep_signal=True)
        nxt: Instrument | None = None
        if self.resolver is not None:
            try:
                nxt = self.resolver.future(
                    book.instrument,
                    ts.date() + timedelta(days=1),
                    book.spec.which,
                    book.spec.roll_days_before_expiry,
                )
            except ExecutionError as exc:
                self.note(ts, f"{book.key} roll failed: {exc}")
        series = self.contract_series(book, nxt) if nxt is not None else None
        k = series.at(ts) if series is not None else None
        if nxt is None or series is None or k is None or nxt.key == old.key:
            self.note(ts, f"{book.key} roll failed: no next contract bars; position closed")
            self._drop(book)
            return
        qty = lots * nxt.lot_size
        ref = float(series.c[k])
        side = pos.exec_pos.side
        slipped = self.slip(ref, side.entry_order_side, qty, series, k, nxt)
        when = ts.to_pydatetime()
        costs = self.leg_costs(
            nxt,
            side.entry_order_side,
            qty,
            ref,
            slipped,
            when,
            is_entry=True,
            product=Product.NRML,
        )
        from backtestlab.data.derivatives import RollPolicy, next_roll

        pos.execution = Execution(nxt, side, lots, f"rolled from {old.tradingsymbol}")
        pos.series = series
        pos.exec_pos = Position(
            instrument=nxt.key,
            side=side,
            quantity=qty,
            entry_time=when,
            entry_price=ref,
            entry_costs=costs,
            tag=f"rolled from {old.tradingsymbol}",
        )
        pos.entry_costs = costs
        pos.used_capital = qty * self.unit_capital(nxt, side, slipped, ref, Product.NRML)
        pos.roll_on = next_roll(
            nxt, RollPolicy(days_before_expiry=book.spec.roll_days_before_expiry)
        )
        pos.marked = i
        self.cash -= costs.total
        self.note(ts, f"{book.key} rolled {old.tradingsymbol} -> {nxt.tradingsymbol} at {ref:g}")

    def _drop(self, book: SymbolBook) -> None:
        book.pos = None
        book.ctx.position, book.ctx.open_position = 0, None


def _lots_floor(units: float, inst: Instrument) -> int:
    if not math.isfinite(units) or units <= 0:
        return 0
    return math.floor(units / inst.lot_size + 1e-9) * inst.lot_size


def settlement_price(pos: _Open, book: SymbolBook, i: int) -> float:
    """Expiry settlement: futures at the contract's close; options at intrinsic value against
    the underlying's close (the signal series, when it is the underlying)."""
    inst = pos.execution.instrument
    ts = book.series.stamps[i]
    j = pos.series.at(ts)
    close = float(pos.series.c[j]) if j is not None else pos.exec_pos.entry_price
    if inst.segment is not Segment.OPTIONS or inst.strike is None:
        return close
    spot = float(book.series.c[i])
    if inst.option_type is OptionType.CE:
        return max(0.0, spot - inst.strike)
    return max(0.0, inst.strike - spot)


# --------------------------------------------------------------------------- intrabar


def intrabar_exit(  # noqa: PLR0911
    p: Position, o: float, h: float, lo: float, rule: IntrabarRule
) -> tuple[float, ExitReason] | None:
    """Stop / target hit inside a bar: a gap through a level fills at the open; when both
    levels are inside the range, ``rule`` picks which happened first."""
    long = p.side is Side.LONG
    s, t = p.stop_loss, p.target
    if s is not None and ((long and o <= s) or (not long and o >= s)):
        return o, ExitReason.STOP_LOSS
    if t is not None and ((long and o >= t) or (not long and o <= t)):
        return o, ExitReason.TAKE_PROFIT
    stop_hit = s is not None and ((long and lo <= s) or (not long and h >= s))
    target_hit = t is not None and ((long and h >= t) or (not long and lo <= t))
    if stop_hit and target_hit:
        assert s is not None
        assert t is not None
        if rule == "target_first" or (rule == "nearest_open" and abs(t - o) < abs(s - o)):
            return t, ExitReason.TAKE_PROFIT
        return s, ExitReason.STOP_LOSS
    if stop_hit:
        assert s is not None
        return s, ExitReason.STOP_LOSS
    if target_hit:
        assert t is not None
        return t, ExitReason.TAKE_PROFIT
    return None


def _mark(pos: _Open, book: SymbolBook, i: int) -> None:
    """Fold bar ``i`` into the positions' excursions and bar counts (once per bar)."""
    if pos.marked == i:
        return
    pos.marked = i
    s = book.series
    pos.signal_pos = pos.signal_pos.on_bar(float(s.h[i]), float(s.lo[i]))
    j = pos.series.at(s.stamps[i])
    if j is not None:
        pos.exec_pos = pos.exec_pos.on_bar(float(pos.series.h[j]), float(pos.series.lo[j]))
    else:
        pos.exec_pos = pos.exec_pos.model_copy(update={"bars_held": pos.exec_pos.bars_held + 1})


# --------------------------------------------------------------------------- the loop


SymbolData = tuple[Instrument, Mapping[Timeframe, pd.DataFrame]]


def simulate(  # noqa: PLR0912, PLR0915 - the event loop reads best as one function
    books: Sequence[SymbolBook], broker: Broker
) -> None:
    """Run the event loop over every book on one shared clock."""
    cfg, result = broker.cfg, broker.result
    broker.books = list(books)
    same_bar = broker.p.fill.timing == "same_bar"
    live_books = [b for b in books if b.n]
    if not live_books:
        return
    stamps = sorted({int(v) for b in live_books for v in b.series.stamps.as_unit("ns").asi8})
    tz = live_books[0].series.stamps.tz
    first_ts = (
        min(int(b.series.stamps.as_unit("ns").asi8[b.first]) for b in live_books if b.first < b.n)
        if any(b.first < b.n for b in live_books)
        else None
    )
    for b in live_books:
        b.ctx.equity = cfg.initial_capital
        b.strategy.on_init(b.ctx)
    eq_index: list[pd.Timestamp] = []
    eq_values: list[float] = []

    def free_slots() -> int:
        if cfg.max_positions is None:
            return 1 << 30
        return cfg.max_positions - len(broker.open_positions())

    def fill_entries(active: list[tuple[SymbolBook, int]], *, at_close: bool) -> None:
        cands = [
            (b, i)
            for b, i in active
            if b.pending_entry is not None and b.pos is None and b.pending_exit is None
        ]
        cands.sort(
            key=lambda bi: (bi[0].rank_value(cast(_Pending, bi[0].pending_entry), cfg), bi[0].order)
        )
        for b, i in cands:
            pend = b.pending_entry
            assert pend is not None
            if at_close and pend.signal.order_type is not OrderType.MARKET:
                continue  # limit / stop orders work from the next bar
            if free_slots() <= 0:
                broker.note(b.series.stamps[i], f"{b.key} entry skipped: no free portfolio slot")
                b.pending_entry = None
                continue
            got = broker.try_enter(b, i, pend, at_close=at_close)
            if got is False:
                pend.remaining -= 1
                if pend.remaining <= 0:
                    b.pending_entry = None
                continue
            b.pending_entry = None
            if got and b.pos is not None:
                b.ctx.position = b.pos.signal_pos.side.sign * b.pos.quantity
                b.ctx.open_position = b.pos.signal_pos

    def fill_exits(active: list[tuple[SymbolBook, int]], *, at_close: bool) -> None:
        for b, i in active:
            if b.pending_exit is not None and b.pos is not None:
                reason, note = b.pending_exit
                j = b.pos.series.at(b.series.stamps[i])
                col = b.pos.series.c if at_close else b.pos.series.o
                broker.close(b, i, float(col[j]) if j is not None else None, reason, note)
            b.pending_exit = None

    def exit_at_open(active: list[tuple[SymbolBook, int]]) -> None:
        """``NextOpenExit``: a position opened on an earlier bar closes at this bar's open."""
        for b, i in active:
            if b.pos is None or not any(isinstance(r, NextOpenExit) for r in b.rules):
                continue
            j = b.pos.series.at(b.series.stamps[i])
            px = float(b.pos.series.o[j]) if j is not None else None
            broker.close(b, i, px, ExitReason.TIME_EXIT, "next open")
            b.pending_exit = None

    for raw in stamps:
        ts = pd.Timestamp(raw, tz="UTC").tz_convert(tz)
        active = [(b, i) for b in live_books if (i := b.series.at(ts)) is not None]

        # ---- 1. the open: pending orders fill (ctx still shows the previous close)
        if not same_bar:
            fill_exits(active, at_close=False)
        exit_at_open(active)
        fill_entries(active, at_close=False)

        # ---- 2. intrabar stops / targets on the signal series
        for b, i in active:
            pos = b.pos
            if pos is None:
                continue
            s = b.series
            hit = intrabar_exit(pos.signal_pos, s.o[i], s.h[i], s.lo[i], cfg.intrabar)
            if hit is None:
                continue
            level, reason = hit
            if reason is ExitReason.STOP_LOSS:
                reason = pos.stop_reason
            _mark(pos, b, i)
            if pos.series is s:
                px: float | None = level
            else:
                j = pos.series.at(ts)
                px = float(pos.series.c[j]) if j is not None else None
            broker.close(b, i, px, reason)

        # ---- 3. the close
        for b, i in active:
            b.i = i
            b.feed.advance(b.ctx, i)
            pos = b.pos
            if pos is None:
                b.ctx.position, b.ctx.open_position = 0, None
                continue
            _mark(pos, b, i)
            for r in b.rules:
                new = r.update(b.ctx, pos.signal_pos)
                if new is not None and _tighter(pos.signal_pos, new):
                    pos.signal_pos = pos.signal_pos.model_copy(update={"stop_loss": new})
                    pos.stop_reason = getattr(r, "reason", ExitReason.STOP_LOSS)
            b.ctx.position = pos.signal_pos.side.sign * pos.quantity
            b.ctx.open_position = pos.signal_pos
            day = ts.date()
            last_of_session = bool(b.session_last[i])
            inst = pos.execution.instrument
            if inst.expiry is not None and last_of_session:
                if pos.roll_on is not None and day >= pos.roll_on:
                    broker.roll(b, i)
                    if b.pos is None:
                        continue
                    pos = b.pos
                    inst = pos.execution.instrument
                elif inst.expiry is not None and day >= inst.expiry:
                    px = settlement_price(pos, b, i)
                    broker.close(
                        b,
                        i,
                        px,
                        ExitReason.EXPIRY,
                        f"expiry {inst.expiry}",
                        settlement=inst.segment is Segment.OPTIONS,
                    )
                    continue
            if pos.square_off and last_of_session:
                j = pos.series.at(ts)
                broker.close(
                    b,
                    i,
                    float(pos.series.c[j]) if j is not None else None,
                    ExitReason.END_OF_DAY,
                    "intraday (MIS) square-off",
                )
                continue
            decision = _close_exit(b.rules, b.ctx, pos)
            if decision is not None:
                if decision.at_close:
                    j = pos.series.at(ts)
                    broker.close(
                        b,
                        i,
                        float(pos.series.c[j]) if j is not None else None,
                        decision.reason,
                        decision.note,
                    )
                else:
                    b.pending_exit = (decision.reason, decision.note)

        # ---- mark equity, then the strategy decides on the closed bar
        equity = broker.equity(ts)
        for b, i in active:
            b.ctx.equity = equity
            if not (b.live(i) and i < b.n - 1):
                continue
            for sig in b.strategy.on_bar(b.ctx) or ():
                result.signals.append(sig)
                if sig.action is SignalAction.EXIT:
                    if b.pos is not None and b.pending_exit is None:
                        b.pending_exit = (ExitReason.SIGNAL, sig.reason)
                    continue
                pend = _Pending(sig, sig.valid_bars, i)
                if b.pos is None or b.pending_exit is not None:
                    b.pending_entry = b.pending_entry or pend
                elif b.pos.signal_pos.side is not sig.side:
                    b.pending_exit = (ExitReason.SIGNAL, f"reverse: {sig.reason}".strip())
                    b.pending_entry = pend
        if same_bar:
            fill_exits(active, at_close=True)
            fill_entries(active, at_close=True)
            equity = broker.equity(ts)
        if first_ts is not None and raw >= first_ts:
            eq_index.append(ts)
            eq_values.append(equity)

    # ---- end of data
    for b in live_books:
        if b.pos is not None:
            last = b.n - 1
            j = b.pos.series.at(b.series.stamps[last])
            broker.close(
                b,
                last,
                float(b.pos.series.c[j]) if j is not None else None,
                ExitReason.END_OF_DATA,
            )
    if eq_values:
        eq_values[-1] = broker.cash
    result.equity = pd.Series(eq_values, index=pd.DatetimeIndex(eq_index), name="equity")
    result.bars = sum(max(0, b.n - b.first) for b in live_books)


def _close_exit(rules: Sequence[ExitRule], ctx: StrategyContext, pos: _Open) -> ExitDecision | None:
    decisions = [d for r in rules if (d := r.check(ctx, pos.signal_pos)) is not None]
    return next((d for d in decisions if d.at_close), decisions[0] if decisions else None)


# --------------------------------------------------------------------------- public API


StrategyRef = tuple[str, dict[str, Any]]


class Backtester:
    """Runs a strategy over one symbol, a set of isolated symbols, or a shared portfolio."""

    def __init__(self, config: EngineConfig | None = None) -> None:
        self.config = config or EngineConfig()

    def run(
        self,
        strategy: Strategy[Any],
        data: Mapping[str, SymbolData] | Sequence[SymbolData],
        *,
        timeframe: Timeframe | None = None,
        execution: ExecutionSpec | str | Mapping[str, Any] | None = None,
        resolver: ContractResolver | None = None,
        bars_for: BarsFor | None = None,
        start: datetime | None = None,
        cache: Any = None,
        fast: bool = False,
    ) -> BacktestResult:
        """Backtest ``strategy`` on ``data`` (instrument + its frames per symbol, in order).

        ``fast=True`` uses the vectorised path when the strategy supports it (same trades,
        validated by tests); otherwise it silently runs the event loop.
        """
        items = list(data.values()) if isinstance(data, Mapping) else list(data)
        if not items:
            raise RunError("No symbols to backtest")
        spec = ExecutionSpec.parse(
            execution if execution is not None else strategy.default_execution
        )
        cfg = self.config
        if cfg.mode == "portfolio" and len(items) > 1:
            return self._portfolio(
                strategy, items, timeframe, spec, resolver, bars_for, start, cache
            )
        results = self._isolated(
            strategy, items, timeframe, spec, resolver, bars_for, start, cache, fast
        )
        if len(results) == 1:
            return results[0]
        return combine(results, strategy, cfg, spec)

    # ---- portfolio

    def _portfolio(  # noqa: PLR0917
        self,
        strategy: Strategy[Any],
        items: list[SymbolData],
        timeframe: Timeframe | None,
        spec: ExecutionSpec,
        resolver: ContractResolver | None,
        bars_for: BarsFor | None,
        start: datetime | None,
        cache: Any,
    ) -> BacktestResult:
        books = [
            SymbolBook(
                copy.deepcopy(strategy),
                inst,
                frames,
                timeframe=timeframe,
                execution=spec,
                start=start,
                cache=cache,
                order=k,
            )
            for k, (inst, frames) in enumerate(items)
        ]
        result = _new_result(strategy, books[0].plan.primary, "portfolio", self.config, spec)
        result.symbols = [b.key for b in books]
        broker = Broker(
            self.config, Plugins.build(self.config), result, resolver=resolver, bars_for=bars_for
        )
        simulate(books, broker)
        result.trades.sort(key=lambda t: (t.entry_time, t.exit_time, t.trade_id))
        return result

    # ---- isolated

    def _isolated(  # noqa: PLR0917
        self,
        strategy: Strategy[Any],
        items: list[SymbolData],
        timeframe: Timeframe | None,
        spec: ExecutionSpec,
        resolver: ContractResolver | None,
        bars_for: BarsFor | None,
        start: datetime | None,
        cache: Any,
        fast: bool,
    ) -> list[BacktestResult]:
        cfg = self.config
        jobs = [
            _Job(_strategy_ref(strategy), inst, frames, timeframe, spec, start, k)
            for k, (inst, frames) in enumerate(items)
        ]
        if cfg.workers > 1 and len(jobs) > 1:
            out = _parallel(jobs, cfg, resolver, bars_for, fast)
            if out is not None:
                return out
        single = len(jobs) == 1
        return [
            run_single(
                strategy if single else copy.deepcopy(strategy),
                j.instrument,
                j.frames,
                cfg,
                timeframe=j.timeframe,
                execution=j.spec,
                resolver=resolver,
                bars_for=bars_for,
                start=j.start,
                cache=cache,
                fast=fast,
            )
            for j in jobs
        ]


def _new_result(
    strategy: Strategy[Any], tf: Timeframe, mode: str, cfg: EngineConfig, spec: ExecutionSpec
) -> BacktestResult:
    return BacktestResult(
        strategy=strategy.name or type(strategy).__name__,
        timeframe=tf,
        mode=mode,
        config=cfg,
        execution=spec,
    )


def run_single(
    strategy: Strategy[Any],
    instrument: Instrument,
    frames: Mapping[Timeframe, pd.DataFrame],
    cfg: EngineConfig,
    *,
    timeframe: Timeframe | None = None,
    execution: ExecutionSpec | None = None,
    resolver: ContractResolver | None = None,
    bars_for: BarsFor | None = None,
    start: datetime | None = None,
    cache: Any = None,
    fast: bool = False,
) -> BacktestResult:
    """One symbol with its own capital (the event loop, or the vectorised path if ``fast``)."""
    spec = execution or ExecutionSpec.parse(strategy.default_execution)
    if fast:
        from backtestlab.engine.vectorised import FastPathUnsupportedError, run_vectorised

        try:
            return cast(
                BacktestResult,
                run_vectorised(
                    strategy,
                    instrument,
                    frames,
                    cfg,
                    timeframe=timeframe,
                    execution=spec,
                    start=start,
                    cache=cache,
                ),
            )
        except FastPathUnsupportedError:
            pass
    plan = TimeframePlan.for_strategy(strategy, timeframe or Timeframe.D1)
    primary = frames.get(plan.primary)
    if primary is None or primary.empty:  # e.g. listed after a walk-forward window ends
        empty = _new_result(strategy, plan.primary, "single", cfg, spec)
        empty.symbols = [instrument.key]
        empty.notes.append("no bars")
        return empty
    book = SymbolBook(
        strategy,
        instrument,
        frames,
        timeframe=timeframe,
        execution=spec,
        start=start,
        cache=cache,
    )
    result = _new_result(strategy, book.plan.primary, "single", cfg, spec)
    result.symbols = [book.key]
    broker = Broker(cfg, Plugins.build(cfg), result, resolver=resolver, bars_for=bars_for)
    if book.n == 0:
        result.notes.append("no bars")
        return result
    simulate([book], broker)
    return result


def combine(
    results: Sequence[BacktestResult],
    strategy: Strategy[Any],
    cfg: EngineConfig,
    spec: ExecutionSpec,
) -> BacktestResult:
    """Isolated results as one: trades of all symbols, summed equity curves."""
    out = _new_result(strategy, results[0].timeframe, "isolated", cfg, spec)
    for r in results:
        sym = r.symbols[0] if r.symbols else f"#{len(out.per_symbol)}"
        out.per_symbol[sym] = r
        out.symbols.append(sym)
        out.trades.extend(r.trades)
        out.signals.extend(r.signals)
        out.notes.extend(f"{sym}: {n}" for n in r.notes)
        out.bars += r.bars
    curves = [r.equity for r in results if len(r.equity)]
    if curves:
        # before a symbol's first bar its capital sits idle at the initial amount
        frame = pd.concat(curves, axis=1).sort_index().ffill().fillna(cfg.initial_capital)
        missing = len(results) - len(curves)
        out.equity = frame.sum(axis=1) + missing * cfg.initial_capital
        out.equity.name = "equity"
    out.trades.sort(key=lambda t: (t.entry_time, t.instrument, t.trade_id))
    return out


# --------------------------------------------------------------------------- parallel


@dataclass
class _Job:
    strategy: StrategyRef | Strategy[Any]
    instrument: Instrument
    frames: Mapping[Timeframe, pd.DataFrame]
    timeframe: Timeframe | None
    spec: ExecutionSpec
    start: datetime | None
    order: int


def _strategy_ref(strategy: Strategy[Any]) -> StrategyRef | Strategy[Any]:
    """A registered strategy travels to worker processes by name + params."""
    name = strategy.name
    if (
        name
        and name in registry.strategies.names()
        and type(strategy) is registry.strategies.get(name)
    ):
        return (name, strategy.params.model_dump(mode="json"))
    return strategy


def _worker(  # noqa: PLR0917
    job: _Job,
    cfg: EngineConfig,
    plugin_dirs: tuple[str, ...],
    resolver: ContractResolver | None,
    bars_for: BarsFor | None,
    fast: bool,
) -> BacktestResult:
    for d in plugin_dirs:
        registry.add_plugin_dir(d)
    strat = job.strategy
    if isinstance(strat, tuple):
        strat = registry.strategies.create(strat[0], strat[1])
    return run_single(
        strat,
        job.instrument,
        job.frames,
        cfg,
        timeframe=job.timeframe,
        execution=job.spec,
        resolver=resolver,
        bars_for=bars_for,
        start=job.start,
        fast=fast,
    )


def _parallel(
    jobs: list[_Job],
    cfg: EngineConfig,
    resolver: ContractResolver | None,
    bars_for: BarsFor | None,
    fast: bool,
) -> list[BacktestResult] | None:
    """Run jobs in worker processes; results come back in job order. ``None`` if the work
    cannot be sent to other processes (unpicklable strategy / resolver)."""
    import pickle
    from concurrent.futures import ProcessPoolExecutor

    dirs = tuple(str(p) for p in registry.plugin_dirs())
    try:
        pickle.dumps((jobs[0].strategy, resolver, bars_for, cfg))
    except Exception:
        return None
    workers = min(cfg.workers, len(jobs))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_worker, j, cfg, dirs, resolver, bars_for, fast) for j in jobs]
        return [f.result() for f in futures]


Loader = Callable[[Instrument, Timeframe], pd.DataFrame | None]

__all__ = [
    "BacktestResult",
    "Backtester",
    "Broker",
    "EngineConfig",
    "MarginConfig",
    "Plugins",
    "SymbolBook",
    "combine",
    "intrabar_exit",
    "run_single",
    "settlement_price",
    "simulate",
]
