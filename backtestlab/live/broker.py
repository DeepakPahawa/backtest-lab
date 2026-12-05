"""Brokers the live engine trades through. The engine only knows the :class:`Broker` protocol,
so another broker (or a different Kite account type) is one new class, nothing else.

* :class:`KiteBroker` - real orders through Kite Connect (CNC delivery buys, GTT target sells).
* :class:`PaperBroker` - the same calls simulated against live Kite quotes, with its cash,
  orders and GTTs kept in the live database.

Order placement is never retried blindly: an error that leaves the outcome unknown (timeout,
dropped connection, 5xx) raises :class:`OrderOutcomeUnknownError`, and reconciliation looks
the order up by its ``tag`` instead, so a flaky network can never buy twice.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any, Literal, Protocol

from backtestlab.data.kite_auth import KiteAuth, TokenExpiredError
from backtestlab.data.timeutil import now_ist
from backtestlab.live.store import LiveStore
from backtestlab.log import get_logger

log = get_logger(__name__)

OrderType = Literal["LIMIT", "MARKET"]
FINAL_ORDER = frozenset({"COMPLETE", "REJECTED", "CANCELLED"})
GTT_DONE = frozenset({"triggered"})
GTT_GONE = frozenset({"cancelled", "deleted", "expired", "rejected", "disabled"})


class BrokerError(RuntimeError):
    pass


class OrderRejectedError(BrokerError):
    """The broker refused the order; nothing was placed."""


class OrderOutcomeUnknownError(BrokerError):
    """The request may or may not have reached the exchange; reconcile by tag."""


@dataclass(frozen=True)
class Quote:
    symbol: str
    last_price: float
    open: float
    high: float
    low: float
    prev_close: float
    volume: float = 0.0


@dataclass(frozen=True)
class OrderUpdate:
    order_id: str
    status: str
    """The broker's status, upper case: ``OPEN`` / ``COMPLETE`` / ``REJECTED`` / ``CANCELLED`` /
    anything in between (``TRIGGER PENDING``, ``VALIDATION PENDING``, ...)."""
    filled_qty: int
    avg_price: float | None
    message: str = ""

    @property
    def final(self) -> bool:
        return self.status in FINAL_ORDER


class Broker(Protocol):
    name: str

    def available_cash(self) -> float: ...

    def quotes(self, symbols: list[str], exchange: str) -> dict[str, Quote]: ...

    def place_buy(
        self,
        *,
        symbol: str,
        exchange: str,
        qty: int,
        order_type: OrderType,
        price: float | None,
        tag: str,
    ) -> str: ...

    def order_status(self, order_id: str) -> OrderUpdate: ...

    def find_order_by_tag(self, tag: str) -> OrderUpdate | None: ...

    def place_gtt_sell(
        self, *, symbol: str, exchange: str, qty: int, trigger: float, last_price: float
    ) -> str: ...

    def gtt_status(self, gtt_id: str) -> str: ...


# --------------------------------------------------------------------------- Kite


def _upper(value: Any) -> str:
    return str(value or "").upper()


def _update(row: dict[str, Any]) -> OrderUpdate:
    avg = row.get("average_price")
    return OrderUpdate(
        order_id=str(row["order_id"]),
        status=_upper(row.get("status")),
        filled_qty=int(row.get("filled_quantity") or 0),
        avg_price=float(avg) if avg else None,
        message=str(row.get("status_message") or ""),
    )


class KiteBroker:
    """Kite Connect, CNC (delivery) product. Give a ``KiteConnect`` client, or a factory that
    builds one on first use (so a broker can exist before today's login)."""

    name = "kite"

    def __init__(self, kite: Any = None, *, factory: Callable[[], Any] | None = None) -> None:
        if kite is None and factory is None:
            raise ValueError("give a Kite client or a factory")
        self._kite = kite
        self._factory = factory

    @property
    def kite(self) -> Any:
        if self._kite is None:
            assert self._factory is not None
            self._kite = self._factory()
        return self._kite

    @classmethod
    def from_settings(cls, settings: Any) -> KiteBroker:
        return cls(factory=lambda: KiteAuth.from_settings(settings).client())

    def _call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Read-only calls: a rejected token becomes :class:`TokenExpiredError`."""
        from kiteconnect import exceptions as kex

        try:
            return fn(*args, **kwargs)
        except kex.TokenException as exc:
            raise TokenExpiredError(
                "Kite rejected the access token (it expires daily ~06:00 IST)"
            ) from exc

    def available_cash(self) -> float:
        """Cash usable for delivery buys right now. Pledged collateral cannot pay for CNC
        buys, so this is ``available.live_balance`` (falling back to ``net``)."""
        eq = self._call(self.kite.margins, "equity")
        avail = eq.get("available") or {}
        value = avail.get("live_balance")
        if value is None:
            value = eq.get("net", 0.0)
        return max(0.0, float(value))

    def quotes(self, symbols: list[str], exchange: str) -> dict[str, Quote]:
        keys = [f"{exchange}:{s}" for s in symbols]
        raw = self._call(self.kite.quote, keys) if keys else {}
        out: dict[str, Quote] = {}
        for sym, key in zip(symbols, keys, strict=True):
            q = raw.get(key)
            if not q or not q.get("last_price"):
                continue
            ohlc = q.get("ohlc") or {}
            ltp = float(q["last_price"])
            out[sym] = Quote(
                symbol=sym,
                last_price=ltp,
                open=float(ohlc.get("open") or ltp),
                high=float(ohlc.get("high") or ltp),
                low=float(ohlc.get("low") or ltp),
                prev_close=float(ohlc.get("close") or ltp),
                volume=float(q.get("volume") or 0.0),
            )
        return out

    def place_buy(
        self,
        *,
        symbol: str,
        exchange: str,
        qty: int,
        order_type: OrderType,
        price: float | None,
        tag: str,
    ) -> str:
        import requests
        from kiteconnect import exceptions as kex

        params: dict[str, Any] = {
            "variety": "regular",
            "exchange": exchange,
            "tradingsymbol": symbol,
            "transaction_type": "BUY",
            "quantity": qty,
            "product": "CNC",
            "order_type": order_type,
            "validity": "DAY",
            "tag": tag,
        }
        if order_type == "LIMIT":
            params["price"] = price
        try:
            return str(self.kite.place_order(**params))
        except kex.TokenException as exc:
            raise TokenExpiredError("Kite rejected the access token") from exc
        except (kex.InputException, kex.OrderException, kex.PermissionException) as exc:
            raise OrderRejectedError(str(exc)) from exc
        except (kex.NetworkException, requests.RequestException, kex.GeneralException) as exc:
            raise OrderOutcomeUnknownError(f"{type(exc).__name__}: {exc}") from exc

    def order_status(self, order_id: str) -> OrderUpdate:
        history = self._call(self.kite.order_history, order_id)
        if not history:
            raise BrokerError(f"Kite has no history for order {order_id}")
        return _update(history[-1])

    def find_order_by_tag(self, tag: str) -> OrderUpdate | None:
        rows = [o for o in self._call(self.kite.orders) if o.get("tag") == tag]
        return _update(rows[-1]) if rows else None

    def place_gtt_sell(
        self, *, symbol: str, exchange: str, qty: int, trigger: float, last_price: float
    ) -> str:
        """Single-leg GTT: when LTP reaches ``trigger``, a CNC LIMIT sell at ``trigger``."""
        from kiteconnect import exceptions as kex

        try:
            out = self.kite.place_gtt(
                trigger_type=self.kite.GTT_TYPE_SINGLE,
                tradingsymbol=symbol,
                exchange=exchange,
                trigger_values=[trigger],
                last_price=last_price,
                orders=[
                    {
                        "exchange": exchange,
                        "tradingsymbol": symbol,
                        "transaction_type": "SELL",
                        "quantity": qty,
                        "order_type": "LIMIT",
                        "product": "CNC",
                        "price": trigger,
                    }
                ],
            )
        except kex.TokenException as exc:
            raise TokenExpiredError("Kite rejected the access token") from exc
        except kex.KiteException as exc:
            raise BrokerError(f"GTT not placed: {exc}") from exc
        return str(out["trigger_id"])

    def gtt_status(self, gtt_id: str) -> str:
        return str(self._call(self.kite.get_gtt, int(gtt_id)).get("status", "")).lower()


# --------------------------------------------------------------------------- paper


@dataclass
class _PaperOrder:
    order_id: str
    symbol: str
    qty: int
    order_type: str
    price: float | None
    tag: str
    day: str
    status: str = "OPEN"
    avg_price: float | None = None
    filled_qty: int = 0


class PaperBroker:
    """Simulated broker over a live quote source. A LIMIT buy fills at the LTP when the LTP is
    at or below the limit (otherwise it waits, and expires at the end of the day); a GTT
    triggers when the LTP reaches the trigger. State is kept under ``live_state['paper']``."""

    name = "paper"
    KEY = "paper"

    def __init__(
        self,
        store: LiveStore,
        quote_source: Callable[[list[str], str], dict[str, Quote]],
        *,
        starting_cash: float,
        clock: Callable[[], datetime] = now_ist,
    ) -> None:
        self.store = store
        self.quote_source = quote_source
        self.starting_cash = starting_cash
        self.clock = clock

    # ---- state

    def _load(self) -> dict[str, Any]:
        state = self.store.get_state(self.KEY)
        if state is None:
            state = {"cash": self.starting_cash, "orders": {}, "gtts": {}, "seq": 0}
            self.store.set_state(self.KEY, state)
        return state

    def _save(self, state: dict[str, Any]) -> None:
        self.store.set_state(self.KEY, state)

    @staticmethod
    def _next_id(state: dict[str, Any], prefix: str) -> str:
        state["seq"] = int(state.get("seq", 0)) + 1
        return f"{prefix}{state['seq']:06d}"

    def _ltp(self, symbol: str, exchange: str = "NSE") -> float | None:
        q = self.quote_source([symbol], exchange).get(symbol)
        return q.last_price if q else None

    def _try_fill(self, state: dict[str, Any], order: _PaperOrder) -> None:
        if order.status != "OPEN":
            return
        if order.day != self.clock().date().isoformat():
            order.status = "CANCELLED"  # DAY validity
            return
        ltp = self._ltp(order.symbol)
        if ltp is None or (order.order_type == "LIMIT" and order.price and ltp > order.price):
            return
        cost = ltp * order.qty
        if cost > state["cash"] + 1e-6:
            order.status = "REJECTED"
            return
        state["cash"] -= cost
        order.status, order.avg_price, order.filled_qty = "COMPLETE", ltp, order.qty

    # ---- Broker

    def available_cash(self) -> float:
        return float(self._load()["cash"])

    def quotes(self, symbols: list[str], exchange: str) -> dict[str, Quote]:
        return self.quote_source(symbols, exchange)

    def place_buy(
        self,
        *,
        symbol: str,
        exchange: str,
        qty: int,
        order_type: OrderType,
        price: float | None,
        tag: str,
    ) -> str:
        state = self._load()
        order = _PaperOrder(
            order_id=self._next_id(state, "P"),
            symbol=symbol,
            qty=qty,
            order_type=order_type,
            price=price,
            tag=tag,
            day=self.clock().date().isoformat(),
        )
        self._try_fill(state, order)
        state["orders"][order.order_id] = asdict(order)
        self._save(state)
        return order.order_id

    def _order(self, state: dict[str, Any], order_id: str) -> _PaperOrder:
        try:
            return _PaperOrder(**state["orders"][order_id])
        except KeyError:
            raise BrokerError(f"unknown paper order {order_id}") from None

    def order_status(self, order_id: str) -> OrderUpdate:
        state = self._load()
        order = self._order(state, order_id)
        self._try_fill(state, order)
        state["orders"][order_id] = asdict(order)
        self._save(state)
        return OrderUpdate(order_id, order.status, order.filled_qty, order.avg_price)

    def find_order_by_tag(self, tag: str) -> OrderUpdate | None:
        state = self._load()
        for oid, row in state["orders"].items():
            if row["tag"] == tag:
                return OrderUpdate(oid, row["status"], row["filled_qty"], row["avg_price"])
        return None

    def place_gtt_sell(
        self, *, symbol: str, exchange: str, qty: int, trigger: float, last_price: float
    ) -> str:
        state = self._load()
        gid = self._next_id(state, "G")
        state["gtts"][gid] = {
            "symbol": symbol,
            "exchange": exchange,
            "qty": qty,
            "trigger": trigger,
            "status": "active",
        }
        self._save(state)
        return gid

    def gtt_status(self, gtt_id: str) -> str:
        state = self._load()
        gtt = state["gtts"].get(gtt_id)
        if gtt is None:
            return "deleted"
        if gtt["status"] == "active":
            ltp = self._ltp(gtt["symbol"], gtt["exchange"])
            if ltp is not None and ltp >= gtt["trigger"]:
                gtt["status"] = "triggered"
                state["cash"] += gtt["qty"] * gtt["trigger"]
                self._save(state)
        return str(gtt["status"])

    def reset(self) -> None:
        self.store.set_state(
            self.KEY, {"cash": self.starting_cash, "orders": {}, "gtts": {}, "seq": 0}
        )


def make_tag(day: date, symbol: str) -> str:
    """Kite order tags are at most 20 alphanumeric characters: ``bl`` + yymmdd + up to 8
    characters of the symbol + 4 hex of its hash (so long symbols never collide)."""
    clean = "".join(c for c in symbol if c.isalnum())[:8]
    digest = hashlib.sha1(symbol.encode(), usedforsecurity=False).hexdigest()[:4]
    return f"bl{day:%y%m%d}{clean}{digest}"
