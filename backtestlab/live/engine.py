"""The live trading loop.

``run_cycle`` (once a day, at ``LIVE__EVAL_TIME``): evaluate the strategy on today's forming
daily candle for every watched symbol, size each buy at most ``max_alloc_pct`` of the cash
still free in this cycle, pass it through the risk gate and place it.

``reconcile`` (every few minutes in market hours): sync working orders; when a buy fills, place
a GTT sell at ``average price x (1 + target_pct)``; notice GTTs that triggered (position closed)
or vanished (position unprotected). The GTT lives at the broker, so the target works even while
this process is down.

Every decision and broker call is written to the audit trail.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from backtestlab.core.enums import Exchange
from backtestlab.data.kite_auth import TokenExpiredError
from backtestlab.data.timeutil import now_ist
from backtestlab.live.broker import (
    GTT_DONE,
    GTT_GONE,
    Broker,
    BrokerError,
    OrderRejectedError,
    OrderUpdate,
    make_tag,
)
from backtestlab.live.notify import Notifier
from backtestlab.live.risk import RiskSnapshot, check_order
from backtestlab.live.signals import SignalResult, evaluate_signals, load_strategy
from backtestlab.live.sizing import DEFAULT_TICK, limit_price, size_order, target_price
from backtestlab.live.store import LiveStore, aware
from backtestlab.log import get_logger
from backtestlab.settings import LiveSettings

log = get_logger(__name__)

UNKNOWN_GRACE = timedelta(minutes=10)
"""An order the broker never acknowledged and cannot find by tag after this long is FAILED."""
DEAD = ("REJECTED", "FAILED")


class LiveEngine:
    def __init__(
        self,
        cfg: LiveSettings,
        *,
        store: LiveStore,
        broker: Broker,
        notifier: Notifier,
        data_ctx: Any,
        clock: Callable[[], datetime] = now_ist,
        top_up: Callable[[list[str]], Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self.store = store
        self.broker = broker
        self.notifier = notifier
        self.ctx = data_ctx
        self.clock = clock
        self.top_up = top_up

    @property
    def mode(self) -> str:
        return self.cfg.mode

    # ------------------------------------------------------------------ switches

    def watchlist(self) -> list[str]:
        saved = self.store.get_state("watchlist")
        return list(saved["symbols"]) if saved else list(self.cfg.watchlist)

    def set_watchlist(self, symbols: list[str]) -> list[str]:
        clean = list(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))
        self.store.set_state("watchlist", {"symbols": clean})
        self._audit("watchlist", symbols=clean)
        return clean

    def set_kill_switch(self, on: bool, reason: str = "") -> None:
        self.store.set_state("kill_switch", {"on": on, "reason": reason})
        self._audit("kill_switch", on=on, reason=reason)
        self._say(f"Kill switch {'ON' if on else 'off'}" + (f": {reason}" if reason else ""))

    def set_armed(self, on: bool) -> None:
        self.store.set_state("armed", {"on": on})
        self._audit("armed", on=on)
        self._say(f"Live trading {'ARMED' if on else 'disarmed'} ({self.mode} mode)")

    def status(self) -> dict[str, Any]:
        today = self.clock().date()
        return {
            "enabled": self.cfg.enabled,
            "mode": self.mode,
            "armed": self.store.flag("armed"),
            "kill_switch": self.store.flag("kill_switch"),
            "strategy": self.cfg.strategy,
            "target_pct": self.cfg.target_pct,
            "max_alloc_pct": self.cfg.max_alloc_pct,
            "eval_time": self.cfg.eval_time,
            "watchlist": self.watchlist(),
            "open_positions": len(self.store.open_positions(self.mode)),
            "today_signals": self.store.signals(since=today),
        }

    # ------------------------------------------------------------------ helpers

    def _audit(self, event: str, symbol: str | None = None, **detail: Any) -> None:
        self.store.audit(event, self.mode, symbol, **detail)

    def _say(self, text: str) -> None:
        prefix = "[PAPER] " if self.mode == "paper" else "[LIVE] "
        try:
            self.notifier.send(prefix + text)
        except Exception:  # notifications must never break trading
            log.warning("notify_failed")

    def _tick(self, symbol: str) -> float:
        try:
            inst = self.ctx.master.get(Exchange(self.cfg.exchange), symbol)
            tick = float(inst.tick_size or 0)
        except Exception:
            return DEFAULT_TICK
        return tick if tick > 0 else DEFAULT_TICK

    # ------------------------------------------------------------------ daily cycle

    def run_cycle(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Evaluate today's signals and place the buys. ``dry_run`` evaluates and sizes
        everything but places nothing (and records the verdicts as ``DRY_RUN``)."""
        now = self.clock()
        today = now.date()
        if not dry_run and not self.ctx.calendar.is_trading_day(today):
            return {"status": "skipped", "message": "not a trading day"}
        if not dry_run and self.store.flag("kill_switch"):
            self._audit("cycle_skipped", reason="kill switch")
            self._say("Daily check skipped: kill switch is on.")
            return {"status": "skipped", "message": "kill switch is on"}

        strategy = load_strategy(self.cfg.strategy)
        symbols = self.watchlist()
        if self.top_up is not None:
            try:
                self.top_up(symbols)
            except TokenExpiredError:
                raise
            except Exception as exc:  # the staleness check below decides whether it matters
                self._audit("top_up_failed", error=f"{type(exc).__name__}: {exc}")
        quotes = self.broker.quotes(symbols, self.cfg.exchange)
        results = evaluate_signals(
            strategy, symbols, self.cfg.exchange, quotes, ctx=self.ctx, today=today
        )
        self._audit(
            "signals",
            dry_run=dry_run,
            fired=[r.symbol for r in results if r.fired],
            errors={r.symbol: r.error for r in results if r.error},
        )

        cash_left = cash_start = self.broker.available_cash()
        day_orders = [o for o in self.store.day_orders(today, self.mode) if o.status not in DEAD]
        spent = sum((o.filled_qty or o.qty) * (o.avg_price or o.price or 0.0) for o in day_orders)
        held = {p.symbol for p in self.store.open_positions(self.mode)}
        held |= self.store.pending_symbols(self.mode)
        ordered = {o.symbol for o in day_orders if o.strategy == self.cfg.strategy}
        count = len(day_orders)

        report: list[dict[str, Any]] = []
        for res in results:
            entry = self._decide(
                res,
                today=today,
                now=now,
                dry_run=dry_run,
                cash_left=cash_left,
                spent=spent,
                count=count,
                held=held,
                ordered=ordered,
            )
            report.append(entry)
            if entry["decision"] == "ORDERED":
                value = entry["qty"] * entry["price"]
                cash_left -= value
                spent += value
                count += 1
                held.add(res.symbol)
                ordered.add(res.symbol)

        fired = [e for e in report if e["fired"]]
        if not dry_run:
            summary = ", ".join(f"{e['symbol']}: {e['decision']}" for e in fired) or "no signals"
            self._say(f"Daily check {today}: {summary}")
            self.reconcile()
        return {
            "status": "ok",
            "dry_run": dry_run,
            "date": today.isoformat(),
            "mode": self.mode,
            "cash_at_start": round(cash_start, 2),
            "results": report,
        }

    def _decide(
        self,
        res: SignalResult,
        *,
        today: date,
        now: datetime,
        dry_run: bool,
        cash_left: float,
        spent: float,
        count: int,
        held: set[str],
        ordered: set[str],
    ) -> dict[str, Any]:
        cfg, sym = self.cfg, res.symbol
        entry: dict[str, Any] = {"symbol": sym, "fired": res.fired, "ltp": res.price}

        def record(decision: str, reason: str = "") -> dict[str, Any]:
            if dry_run and decision not in ("ERROR", "NO_SIGNAL"):
                decision = "DRY_RUN"
            entry.update(decision=decision, reason=reason)
            self.store.save_signal(
                today,
                cfg.strategy,
                sym,
                fired=res.fired,
                price=res.price,
                decision=decision,
                reason=reason,
                detail={**res.detail, **{k: entry.get(k) for k in ("qty", "price", "limited_by")}},
            )
            return entry

        if res.error:
            return record("ERROR", res.error)
        if not res.fired or res.price is None:
            return record("NO_SIGNAL")

        price = (
            limit_price(res.price, cfg.limit_buffer_bps, self._tick(sym))
            if cfg.order_type == "LIMIT"
            else res.price
        )
        size = size_order(
            cash_left=cash_left,
            price=price,
            max_alloc_pct=cfg.max_alloc_pct,
            max_order_value=cfg.max_order_value,
            daily_value_left=cfg.max_daily_value - spent,
        )
        entry.update(qty=size.qty, price=price, limited_by=size.limited_by)
        snap = RiskSnapshot(
            now=now,
            calendar=self.ctx.calendar,
            mode=self.mode,
            enabled=cfg.enabled,
            armed=self.store.flag("armed"),
            kill_switch=self.store.flag("kill_switch"),
            held=frozenset(held),
            ordered_today=frozenset(ordered),
            orders_today=count,
            max_orders_per_day=cfg.max_orders_per_day,
            spent_today=spent,
            max_daily_value=cfg.max_daily_value,
            max_order_value=cfg.max_order_value,
        )
        reason = check_order(snap, symbol=sym, qty=size.qty, price=price)
        if dry_run:
            return record("DRY_RUN", f"would be blocked: {reason}" if reason else "would buy")
        if reason:
            self._audit("blocked", sym, reason=reason, qty=size.qty, price=price)
            self._say(f"{sym} signal BLOCKED: {reason}")
            return record("BLOCKED", reason)
        placed, why = self._place(sym, today, size.qty, price)
        return record("ORDERED" if placed else "BLOCKED", why)

    def _place(self, sym: str, today: date, qty: int, price: float) -> tuple[bool, str]:
        cfg = self.cfg
        row = self.store.create_order(
            tag=make_tag(today, sym),
            trade_date=today,
            strategy=cfg.strategy,
            symbol=sym,
            exchange=cfg.exchange,
            mode=self.mode,
            qty=qty,
            order_type=cfg.order_type,
            price=price if cfg.order_type == "LIMIT" else None,
        )
        if row is None:
            return False, "an order for this symbol already exists today"
        self._audit("order_request", sym, qty=qty, price=price, tag=row.tag)
        try:
            oid = self.broker.place_buy(
                symbol=sym,
                exchange=cfg.exchange,
                qty=qty,
                order_type=cfg.order_type,
                price=price if cfg.order_type == "LIMIT" else None,
                tag=row.tag,
            )
        except TokenExpiredError:
            self.store.update_order(row.id, status="FAILED", message="Kite session expired")
            raise
        except OrderRejectedError as exc:
            self.store.update_order(row.id, status="REJECTED", message=str(exc)[:500])
            self._audit("order_rejected", sym, error=str(exc))
            self._say(f"BUY {qty} {sym} REJECTED by broker: {exc}")
            return False, f"rejected: {exc}"
        except (
            Exception
        ) as exc:  # OrderOutcomeUnknownError or anything unexpected: reconcile by tag
            self.store.update_order(row.id, status="UNKNOWN", message=str(exc)[:500])
            self._audit("order_unknown", sym, error=f"{type(exc).__name__}: {exc}")
            self._say(f"BUY {qty} {sym}: outcome unknown ({exc}); reconciling by tag {row.tag}")
            return True, "outcome unknown; reconciling"
        self.store.update_order(row.id, status="OPEN", broker_order_id=oid)
        self._audit("order_placed", sym, order_id=oid, qty=qty, price=price)
        self._say(f"BUY {qty} {sym} @ {price:.2f} placed (order {oid})")
        return True, f"order {oid}"

    # ------------------------------------------------------------------ reconcile

    def reconcile(self) -> dict[str, Any]:
        """Sync working orders, place missing GTT targets, and close positions whose GTT
        triggered. Safe to run any number of times."""
        out = {"orders": 0, "filled": 0, "gtts_placed": 0, "closed": 0, "unprotected": 0}
        for order in self.store.open_orders():
            if order.mode != self.mode:
                continue
            out["orders"] += 1
            upd = self._order_update(order)
            if upd is None or not upd.final:
                continue
            self.store.update_order(
                order.id,
                status=upd.status,
                filled_qty=upd.filled_qty,
                avg_price=upd.avg_price,
                message=upd.message[:500],
            )
            self._audit("order_final", order.symbol, **upd.__dict__)
            if upd.filled_qty > 0 and upd.avg_price:
                out["filled"] += 1
                self._open_position(order, upd)
            else:
                self._say(f"BUY {order.symbol} {upd.status}: {upd.message or 'no fill'}")

        for pos in self.store.open_positions(self.mode):
            if pos.status != "OPEN":
                continue
            if not pos.gtt_id:
                out["gtts_placed"] += int(self._place_gtt(pos))
                continue
            state = self.broker.gtt_status(pos.gtt_id)
            if state in GTT_DONE:
                self.store.update_position(
                    pos.id,
                    status="CLOSED",
                    closed_at=self.clock(),
                    exit_price=pos.target_price,
                    message=f"GTT {state}",
                )
                pnl = (pos.target_price - pos.entry_price) * pos.qty
                self._audit("position_closed", pos.symbol, gtt=pos.gtt_id, pnl=pnl)
                self._say(
                    f"TARGET HIT {pos.symbol}: sell {pos.qty} @ {pos.target_price:.2f} "
                    f"(entry {pos.entry_price:.2f}, ~₹{pnl:,.0f} before costs)"
                )
                out["closed"] += 1
            elif state in GTT_GONE:
                self.store.update_position(pos.id, status="GTT_GONE", message=f"GTT {state}")
                self._audit("gtt_gone", pos.symbol, gtt=pos.gtt_id, state=state)
                self._say(
                    f"WARNING {pos.symbol}: target GTT {pos.gtt_id} is {state}. The position "
                    "is no longer protected by a target; check Kite."
                )
                out["unprotected"] += 1
        return out

    def _order_update(self, order: Any) -> OrderUpdate | None:
        if order.broker_order_id:
            return self.broker.order_status(order.broker_order_id)
        found = self.broker.find_order_by_tag(order.tag)
        if found is None:
            created = aware(order.created_at)
            if created is not None and self.clock() - created > UNKNOWN_GRACE:
                self.store.update_order(
                    order.id, status="FAILED", message="broker has no order with this tag"
                )
                self._audit("order_not_found", order.symbol, tag=order.tag)
                self._say(f"BUY {order.symbol}: no order found at the broker; marked FAILED")
            return None
        self.store.update_order(order.id, broker_order_id=found.order_id, status="OPEN")
        self._audit("order_found_by_tag", order.symbol, order_id=found.order_id)
        return found

    def _open_position(self, order: Any, upd: OrderUpdate) -> None:
        assert upd.avg_price is not None
        target = target_price(upd.avg_price, self.cfg.target_pct, self._tick(order.symbol))
        pos = self.store.create_position(
            order_id=order.id,
            strategy=order.strategy,
            symbol=order.symbol,
            exchange=order.exchange,
            mode=order.mode,
            qty=upd.filled_qty,
            entry_price=upd.avg_price,
            target_price=target,
        )
        self._say(
            f"FILLED {order.symbol}: {upd.filled_qty} @ {upd.avg_price:.2f}; "
            f"target {target:.2f} (+{self.cfg.target_pct:g}%)"
        )
        self._place_gtt(pos)

    def _place_gtt(self, pos: Any) -> bool:
        try:
            quote = self.broker.quotes([pos.symbol], pos.exchange).get(pos.symbol)
            ltp = quote.last_price if quote else pos.entry_price
            gid = self.broker.place_gtt_sell(
                symbol=pos.symbol,
                exchange=pos.exchange,
                qty=pos.qty,
                trigger=pos.target_price,
                last_price=ltp,
            )
        except TokenExpiredError:
            raise
        except BrokerError as exc:
            first = not pos.message
            self.store.update_position(pos.id, message=f"GTT failed: {exc}"[:500])
            self._audit("gtt_failed", pos.symbol, error=str(exc))
            if first:
                self._say(f"GTT for {pos.symbol} FAILED ({exc}); retrying every reconcile")
            return False
        self.store.update_position(pos.id, gtt_id=gid, message="")
        self._audit("gtt_placed", pos.symbol, gtt=gid, trigger=pos.target_price, qty=pos.qty)
        self._say(f"GTT placed {pos.symbol}: sell {pos.qty} @ {pos.target_price:.2f} (id {gid})")
        return True
