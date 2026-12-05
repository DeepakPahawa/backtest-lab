"""Live trading: signals on today's candle, sizing, the risk gate, the engine's order flow
(idempotency, unknown outcomes, rejections, expired sessions), reconciliation with GTT
targets, and the paper broker. No Kite: a fake broker and a fake data context."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from backtestlab.core.market import IST
from backtestlab.data.calendar import TradingCalendar
from backtestlab.data.kite_auth import KiteSession, SessionCache, TokenExpiredError
from backtestlab.live import engine as engine_mod
from backtestlab.live.broker import (
    OrderOutcomeUnknownError,
    OrderRejectedError,
    OrderUpdate,
    PaperBroker,
    Quote,
    make_tag,
)
from backtestlab.live.engine import LiveEngine
from backtestlab.live.notify import MemoryNotifier
from backtestlab.live.risk import RiskSnapshot, check_order
from backtestlab.live.signals import SignalResult, evaluate_symbol, load_strategy
from backtestlab.live.sizing import limit_price, round_down, size_order, target_price
from backtestlab.live.store import LiveStore
from backtestlab.settings import LiveSettings

CAL = TradingCalendar([])
TODAY = date(2026, 12, 7)  # a Monday
AT_1500 = datetime(2026, 12, 7, 15, 0, tzinfo=IST)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def quote(sym: str, ltp: float) -> Quote:
    return Quote(sym, ltp, ltp, ltp, ltp, ltp)


@dataclass
class FakeBroker:
    """Scriptable broker: quotes, cash, what ``place_buy`` does, and order / GTT states."""

    prices: dict[str, float]
    cash: float = 100_000.0
    name: str = "fake"
    place_error: dict[str, Exception] = field(default_factory=dict)
    placed: list[dict[str, Any]] = field(default_factory=list)
    statuses: dict[str, OrderUpdate] = field(default_factory=dict)
    by_tag: dict[str, OrderUpdate] = field(default_factory=dict)
    gtts: dict[str, dict[str, Any]] = field(default_factory=dict)
    gtt_state: dict[str, str] = field(default_factory=dict)

    def available_cash(self) -> float:
        return self.cash

    def quotes(self, symbols: list[str], exchange: str) -> dict[str, Quote]:
        return {s: quote(s, self.prices[s]) for s in symbols if s in self.prices}

    def place_buy(self, **kw: Any) -> str:
        err = self.place_error.pop(kw["symbol"], None)
        if err is not None:
            raise err
        self.placed.append(kw)
        oid = f"O{len(self.placed)}"
        self.statuses[oid] = OrderUpdate(oid, "OPEN", 0, None)
        return oid

    def fill(self, oid: str, avg: float) -> None:
        qty = next(p["qty"] for n, p in enumerate(self.placed, 1) if f"O{n}" == oid)
        self.statuses[oid] = OrderUpdate(oid, "COMPLETE", qty, avg)

    def order_status(self, order_id: str) -> OrderUpdate:
        return self.statuses[order_id]

    def find_order_by_tag(self, tag: str) -> OrderUpdate | None:
        return self.by_tag.get(tag)

    def place_gtt_sell(self, **kw: Any) -> str:
        gid = f"G{len(self.gtts) + 1}"
        self.gtts[gid] = kw
        self.gtt_state[gid] = "active"
        return gid

    def gtt_status(self, gtt_id: str) -> str:
        return self.gtt_state[gtt_id]


class _NoMaster:
    def get(self, *_: Any, **__: Any) -> Any:
        raise KeyError("no master")


@dataclass
class FakeCtx:
    calendar: TradingCalendar = CAL
    master: Any = field(default_factory=_NoMaster)


@pytest.fixture
def clock() -> Clock:
    return Clock(AT_1500)


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> LiveStore:
    return LiveStore.open(f"sqlite:///{tmp_path / 'results.db'}", clock)


def make_engine(
    store: LiveStore,
    broker: Any,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    fired: dict[str, bool],
    **cfg: Any,
) -> tuple[LiveEngine, MemoryNotifier]:
    """An engine whose strategy verdicts are ``fired`` (symbol -> signal)."""
    settings = LiveSettings(enabled=True, watchlist=list(fired), **cfg)

    def fake_eval(_s: Any, symbols: list[str], _x: str, quotes: dict[str, Quote], **_: Any):  # type: ignore[no-untyped-def]
        return [
            SignalResult(s, fired[s], quotes[s].last_price if s in quotes else None)
            for s in symbols
        ]

    monkeypatch.setattr(engine_mod, "evaluate_signals", fake_eval)
    note = MemoryNotifier()
    eng = LiveEngine(
        settings, store=store, broker=broker, notifier=note, data_ctx=FakeCtx(), clock=clock
    )
    return eng, note


# --------------------------------------------------------------------------- signals


def _bars(closes: list[float]) -> pd.DataFrame:
    days = CAL.sessions(TODAY - timedelta(days=200), TODAY - timedelta(days=1))[-len(closes) :]
    idx = pd.DatetimeIndex([pd.Timestamp(d, tz=IST) for d in days])
    return pd.DataFrame(
        {
            "open": closes,
            "high": [c + 1 for c in closes],
            "low": [c - 1 for c in closes],
            "close": closes,
            "volume": 1000.0,
        },
        index=idx,
    )


DOWN_THEN_FLAT = [100 - 0.25 * i for i in range(60)] + [85.0] * 20


def test_signal_fires_on_todays_candle_from_the_quote() -> None:
    s = load_strategy("etf_ema_rsi_5pct")
    bars = _bars(DOWN_THEN_FLAT)
    up = evaluate_symbol(s, bars, Quote("X", 92, 85, 92, 85, 85), today=TODAY, calendar=CAL)
    flat = evaluate_symbol(s, bars, Quote("X", 85, 85, 85, 85, 85), today=TODAY, calendar=CAL)
    assert up.fired
    assert up.error is None
    assert up.detail["bars"] == len(bars) + 1
    assert not flat.fired


def test_a_stored_partial_bar_for_today_is_replaced_by_the_quote() -> None:
    s = load_strategy("etf_ema_rsi_5pct")
    bars = _bars(DOWN_THEN_FLAT)
    partial = bars.iloc[[-1]].copy()
    partial.index = pd.DatetimeIndex([pd.Timestamp(TODAY, tz=IST)])
    with_partial = pd.concat([bars, partial])  # today's stored bar says 85: no signal
    res = evaluate_symbol(
        s, with_partial, Quote("X", 92, 85, 92, 85, 85), today=TODAY, calendar=CAL
    )
    assert res.fired


def test_stale_history_refuses_to_evaluate() -> None:
    s = load_strategy("etf_ema_rsi_5pct")
    bars = _bars(DOWN_THEN_FLAT).iloc[:-3]
    res = evaluate_symbol(s, bars, quote("X", 92), today=TODAY, calendar=CAL)
    assert not res.fired
    assert res.error is not None
    assert "stale" in res.error


def test_only_daily_rule_strategies_are_liveable() -> None:
    from backtestlab.live.signals import StrategyNotLiveableError

    with pytest.raises(StrategyNotLiveableError):
        load_strategy("sma_crossover")
    with pytest.raises(StrategyNotLiveableError):
        load_strategy("no_such_strategy")


# --------------------------------------------------------------------------- sizing / risk


def test_prices_round_to_the_tick() -> None:
    assert limit_price(100.0, 10) == 100.1
    assert limit_price(99.99, 0) == 99.99
    assert target_price(100.0, 5) == 105.0
    assert target_price(101.37, 5) == 106.44  # 106.4385 rounded up, never short of +5%
    assert round_down(10.009) == 10.0


def test_size_order_takes_the_tightest_limit() -> None:
    s = size_order(
        cash_left=100_000, price=100, max_alloc_pct=50, max_order_value=1e9, daily_value_left=1e9
    )
    assert (s.qty, s.limited_by) == (500, "alloc_pct")
    s = size_order(
        cash_left=100_000,
        price=100,
        max_alloc_pct=50,
        max_order_value=20_000,
        daily_value_left=1e9,
    )
    assert (s.qty, s.limited_by) == (200, "max_order_value")
    s = size_order(
        cash_left=100, price=300, max_alloc_pct=50, max_order_value=1e9, daily_value_left=1e9
    )
    assert s.qty == 0


def _snap(**kw: Any) -> RiskSnapshot:
    base: dict[str, Any] = {
        "now": AT_1500,
        "calendar": CAL,
        "mode": "paper",
        "enabled": True,
        "armed": False,
        "kill_switch": False,
        "max_orders_per_day": 3,
        "max_daily_value": 1e9,
        "max_order_value": 1e9,
    }
    return RiskSnapshot(**(base | kw))


@pytest.mark.parametrize(
    ("kw", "order", "reason"),
    [
        ({}, {}, None),
        ({"kill_switch": True}, {}, "kill switch"),
        ({"enabled": False}, {}, "disabled"),
        ({"mode": "live"}, {}, "not armed"),
        ({"now": datetime(2026, 12, 5, 15, 0, tzinfo=IST)}, {}, "not a trading day"),
        ({"now": datetime(2026, 12, 7, 15, 40, tzinfo=IST)}, {}, "market is closed"),
        ({"held": frozenset({"X"})}, {}, "already held"),
        ({"ordered_today": frozenset({"X"})}, {}, "already ordered"),
        ({"orders_today": 3}, {}, "daily order limit"),
        ({}, {"qty": 0}, "not enough cash"),
        ({"max_order_value": 500.0}, {}, "LIVE__MAX_ORDER_VALUE"),
        ({"spent_today": 1e9}, {}, "daily value limit"),
    ],
)
def test_risk_gate(kw: dict[str, Any], order: dict[str, Any], reason: str | None) -> None:
    args: dict[str, Any] = {"symbol": "X", "qty": 10, "price": 100.0} | order
    got = check_order(_snap(**kw), **args)
    if reason is None:
        assert got is None
    else:
        assert got is not None
        assert reason in got


def test_live_mode_armed_passes() -> None:
    assert check_order(_snap(mode="live", armed=True), symbol="X", qty=1, price=1.0) is None


# --------------------------------------------------------------------------- engine


def test_two_signals_share_the_cash_half_at_a_time(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0, "B": 100.0, "C": 50.0})
    eng, note = make_engine(store, broker, clock, monkeypatch, {"A": True, "B": True, "C": False})
    out = eng.run_cycle()
    assert [(p["symbol"], p["qty"], p["price"]) for p in broker.placed] == [
        ("A", 499, 100.1),
        ("B", 250, 100.1),  # 50% of the 50,050 left
    ]
    assert [r["decision"] for r in out["results"]] == ["ORDERED", "ORDERED", "NO_SIGNAL"]
    assert all(p["tag"].isalnum() and len(p["tag"]) <= 20 for p in broker.placed)
    assert any("Daily check" in m for m in note.messages)


def test_rerun_same_day_never_buys_twice(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0})
    eng, _ = make_engine(store, broker, clock, monkeypatch, {"A": True})
    eng.run_cycle()
    broker.fill("O1", 100.0)
    eng.reconcile()  # filled -> position held
    out = eng.run_cycle()
    assert len(broker.placed) == 1
    assert out["results"][0]["decision"] == "BLOCKED"


def test_kill_switch_and_disabled_block_buys(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0})
    eng, _ = make_engine(store, broker, clock, monkeypatch, {"A": True})
    eng.set_kill_switch(True, "test")
    assert eng.run_cycle()["status"] == "skipped"
    eng.set_kill_switch(False)
    off, _ = make_engine(store, broker, clock, monkeypatch, {"A": True})
    off.cfg = off.cfg.model_copy(update={"enabled": False})
    res = off.run_cycle()["results"][0]
    assert res["decision"] == "BLOCKED"
    assert "disabled" in res["reason"]
    assert broker.placed == []


def test_live_mode_needs_arming(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0})
    eng, _ = make_engine(store, broker, clock, monkeypatch, {"A": True}, mode="live")
    assert eng.run_cycle()["results"][0]["reason"].startswith("live mode is not armed")
    assert broker.placed == []


def test_dry_run_places_nothing(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0})
    eng, _ = make_engine(store, broker, clock, monkeypatch, {"A": True})
    out = eng.run_cycle(dry_run=True)
    assert broker.placed == []
    assert (
        out["results"][0] | {"decision": "DRY_RUN", "qty": 499, "reason": "would buy"}
        == (out["results"][0])
    )
    assert store.signals()[0]["decision"] == "DRY_RUN"


def test_fill_places_gtt_at_plus_target_and_trigger_closes(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0})
    eng, note = make_engine(store, broker, clock, monkeypatch, {"A": True})
    eng.run_cycle()
    broker.fill("O1", 100.05)
    out = eng.reconcile()
    assert out["filled"] == 1
    gtt = broker.gtts["G1"]
    assert (gtt["symbol"], gtt["qty"], gtt["trigger"]) == ("A", 499, 105.06)
    pos = store.positions()[0]
    assert (pos["status"], pos["gtt_id"], pos["entry_price"]) == ("OPEN", "G1", 100.05)

    eng.reconcile()  # nothing changes while the GTT is active
    broker.gtt_state["G1"] = "triggered"
    assert eng.reconcile()["closed"] == 1
    assert store.positions()[0]["status"] == "CLOSED"
    assert any("TARGET HIT A" in m for m in note.messages)


def test_vanished_gtt_marks_position_unprotected(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0})
    eng, note = make_engine(store, broker, clock, monkeypatch, {"A": True})
    eng.run_cycle()
    broker.fill("O1", 100.0)
    eng.reconcile()
    broker.gtt_state["G1"] = "deleted"
    assert eng.reconcile()["unprotected"] == 1
    assert store.positions()[0]["status"] == "GTT_GONE"
    assert any("no longer protected" in m for m in note.messages)


def test_unknown_outcome_is_found_by_tag(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0}, place_error={"A": OrderOutcomeUnknownError("timeout")})
    eng, _ = make_engine(store, broker, clock, monkeypatch, {"A": True})
    eng.run_cycle()
    order = store.orders()[0]
    assert order["status"] == "UNKNOWN"
    assert order["broker_order_id"] is None
    broker.by_tag[order["tag"]] = OrderUpdate("X9", "COMPLETE", 499, 100.0)
    eng.reconcile()
    order = store.orders()[0]
    assert (order["status"], order["broker_order_id"]) == ("COMPLETE", "X9")
    assert store.positions()[0]["gtt_id"] == "G1"
    assert len(broker.placed) == 0  # never re-sent


def test_unknown_order_never_found_fails_after_grace(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0}, place_error={"A": OrderOutcomeUnknownError("timeout")})
    eng, _ = make_engine(store, broker, clock, monkeypatch, {"A": True})
    eng.run_cycle()
    eng.reconcile()
    assert store.orders()[0]["status"] == "UNKNOWN"
    clock.now += timedelta(minutes=11)
    eng.reconcile()
    assert store.orders()[0]["status"] == "FAILED"


def test_rejection_is_not_retried_the_same_day(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0}, place_error={"A": OrderRejectedError("insufficient funds")})
    eng, note = make_engine(store, broker, clock, monkeypatch, {"A": True})
    eng.run_cycle()
    assert store.orders()[0]["status"] == "REJECTED"
    eng.run_cycle()
    assert broker.placed == []
    assert any("REJECTED" in m for m in note.messages)


def test_expired_session_at_placement_is_retried(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0}, place_error={"A": TokenExpiredError("expired")})
    eng, _ = make_engine(store, broker, clock, monkeypatch, {"A": True})
    with pytest.raises(TokenExpiredError):
        eng.run_cycle()
    assert store.orders()[0]["status"] == "FAILED"
    eng.run_cycle()  # after logging in again
    assert len(broker.placed) == 1
    assert store.orders()[0]["status"] == "OPEN"


def test_partial_fill_then_cancel_opens_position_for_filled_qty(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = FakeBroker({"A": 100.0})
    eng, _ = make_engine(store, broker, clock, monkeypatch, {"A": True})
    eng.run_cycle()
    broker.statuses["O1"] = OrderUpdate("O1", "CANCELLED", 120, 100.0)
    eng.reconcile()
    assert store.positions()[0]["qty"] == 120
    assert broker.gtts["G1"]["qty"] == 120


def test_watchlist_override_is_persisted(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    eng, _ = make_engine(store, FakeBroker({}), clock, monkeypatch, {"A": False})
    assert eng.watchlist() == ["A"]
    eng.set_watchlist([" niftybees", "GOLDBEES", "NIFTYBEES"])
    assert eng.watchlist() == ["NIFTYBEES", "GOLDBEES"]
    assert store.recent_audit(1)[0]["event"] == "watchlist"


# --------------------------------------------------------------------------- paper broker


def test_paper_broker_fills_and_triggers(store: LiveStore, clock: Clock) -> None:
    prices = {"A": 100.0}
    paper = PaperBroker(
        store,
        lambda syms, _x: {s: quote(s, prices[s]) for s in syms},
        starting_cash=50_000,
        clock=clock,
    )
    oid = paper.place_buy(
        symbol="A", exchange="NSE", qty=100, order_type="LIMIT", price=100.1, tag="t1"
    )
    st = paper.order_status(oid)
    assert (st.status, st.filled_qty, st.avg_price) == ("COMPLETE", 100, 100.0)
    assert paper.available_cash() == 40_000
    assert paper.find_order_by_tag("t1") is not None
    gid = paper.place_gtt_sell(symbol="A", exchange="NSE", qty=100, trigger=105.0, last_price=100)
    assert paper.gtt_status(gid) == "active"
    prices["A"] = 105.2
    assert paper.gtt_status(gid) == "triggered"
    assert paper.available_cash() == pytest.approx(50_500)


def test_paper_limit_above_market_waits_then_expires(store: LiveStore, clock: Clock) -> None:
    paper = PaperBroker(
        store, lambda syms, _x: {s: quote(s, 101.0) for s in syms}, starting_cash=1e6, clock=clock
    )
    oid = paper.place_buy(
        symbol="A", exchange="NSE", qty=1, order_type="LIMIT", price=100.0, tag="t"
    )
    assert paper.order_status(oid).status == "OPEN"
    clock.now += timedelta(days=1)
    assert paper.order_status(oid).status == "CANCELLED"


def test_paper_engine_end_to_end(
    store: LiveStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    prices = {"A": 100.0}
    paper = PaperBroker(
        store,
        lambda syms, _x: {s: quote(s, prices[s]) for s in syms if s in prices},
        starting_cash=100_000,
        clock=clock,
    )
    eng, _ = make_engine(store, paper, clock, monkeypatch, {"A": True})
    eng.run_cycle()  # places, then reconciles: filled at 100, GTT at 105
    pos = store.positions()[0]
    assert (pos["qty"], pos["target_price"], pos["status"]) == (499, 105.0, "OPEN")
    prices["A"] = 105.0
    eng.reconcile()
    assert store.positions()[0]["status"] == "CLOSED"
    assert paper.available_cash() == pytest.approx(100_000 + 499 * 5)


# --------------------------------------------------------------------------- misc


def test_order_tags_are_kite_safe_and_distinct() -> None:
    a = make_tag(TODAY, "M&M")
    b = make_tag(TODAY, "VERYLONGSYMBOLNAME1")
    c = make_tag(TODAY, "VERYLONGSYMBOLNAME2")
    assert all(t.isalnum() and len(t) <= 20 for t in (a, b, c))
    assert b != c


def test_session_cache_encrypted_at_rest(tmp_path: Path) -> None:
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode()
    path = tmp_path / "s.json"
    sess = KiteSession(access_token="secret-token", user_id="AB1234", login_at=AT_1500)
    SessionCache(path, key).save(sess)
    assert b"secret-token" not in path.read_bytes()
    assert SessionCache(path, key).load() == sess
    assert SessionCache(path, Fernet.generate_key().decode()).load() is None  # wrong key
    SessionCache(path).save(sess)  # a plain file from before the key was set is still read
    assert SessionCache(path, key).load() == sess
