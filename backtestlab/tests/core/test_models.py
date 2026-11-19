from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from backtestlab.core.enums import (
    Exchange,
    ExitReason,
    OptionType,
    OrderType,
    Segment,
    Side,
    SignalIntent,
    TradeOutcome,
)
from backtestlab.core.market import IST
from backtestlab.core.models import (
    BacktestConfig,
    CostBreakdown,
    Instrument,
    Order,
    Signal,
    Trade,
)
from backtestlab.core.timeframe import Timeframe

T0 = datetime(2024, 1, 1, 9, 15, tzinfo=IST)
T1 = datetime(2024, 1, 1, 10, 15, tzinfo=IST)


def equity() -> Instrument:
    return Instrument(
        instrument_token=738561,
        tradingsymbol="RELIANCE",
        exchange=Exchange.NSE,
        segment=Segment.EQUITY,
        sector="Energy",
    )


class TestInstrument:
    def test_key(self) -> None:
        assert equity().key == "NSE:RELIANCE"

    def test_frozen(self) -> None:
        with pytest.raises(ValidationError):
            equity().lot_size = 5  # type: ignore[misc]

    def test_option_requires_fields(self) -> None:
        with pytest.raises(ValidationError, match="missing strike, option_type"):
            Instrument(
                instrument_token=1,
                tradingsymbol="NIFTY24JAN21000CE",
                exchange=Exchange.NFO,
                segment=Segment.OPTIONS,
                expiry=date(2024, 1, 25),
            )

    def test_valid_option(self) -> None:
        opt = Instrument(
            instrument_token=1,
            tradingsymbol="NIFTY24JAN21000CE",
            exchange=Exchange.NFO,
            segment=Segment.OPTIONS,
            lot_size=50,
            expiry=date(2024, 1, 25),
            strike=21000,
            option_type=OptionType.CE,
            underlying="NIFTY",
        )
        assert opt.lot_size == 50

    def test_future_requires_expiry(self) -> None:
        with pytest.raises(ValidationError, match="missing expiry"):
            Instrument(
                instrument_token=2,
                tradingsymbol="NIFTY24JANFUT",
                exchange=Exchange.NFO,
                segment=Segment.FUTURES,
            )

    def test_equity_rejects_derivative_fields(self) -> None:
        with pytest.raises(ValidationError, match="cannot have"):
            Instrument(
                instrument_token=3,
                tradingsymbol="TCS",
                exchange=Exchange.NSE,
                segment=Segment.EQUITY,
                strike=100,
            )

    def test_extra_fields_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            Instrument(
                instrument_token=3,
                tradingsymbol="TCS",
                exchange=Exchange.NSE,
                segment=Segment.EQUITY,
                colour="blue",  # type: ignore[call-arg]
            )


class TestSignal:
    def test_naive_timestamp_rejected(self) -> None:
        with pytest.raises(ValidationError, match="no timezone"):
            Signal(timestamp=datetime(2024, 1, 1, 9, 15), symbol="NSE:TCS", side=Side.BUY)  # noqa: DTZ001

    def test_timestamp_converted_to_ist(self) -> None:
        s = Signal(timestamp=datetime(2024, 1, 1, 3, 45, tzinfo=UTC), symbol="x", side=Side.BUY)
        assert s.timestamp == T0
        assert s.timestamp.tzinfo is IST

    def test_bracket_sanity(self) -> None:
        Signal(timestamp=T0, symbol="x", side=Side.BUY, stop_loss=95, take_profit=110)
        Signal(timestamp=T0, symbol="x", side=Side.SELL, stop_loss=110, take_profit=95)
        with pytest.raises(ValidationError, match="Long signal"):
            Signal(timestamp=T0, symbol="x", side=Side.BUY, stop_loss=110, take_profit=95)
        with pytest.raises(ValidationError, match="Short signal"):
            Signal(timestamp=T0, symbol="x", side=Side.SELL, stop_loss=95, take_profit=110)

    def test_exit_signal_skips_bracket_check(self) -> None:
        Signal(
            timestamp=T0,
            symbol="x",
            side=Side.SELL,
            intent=SignalIntent.EXIT,
            stop_loss=95,
            take_profit=110,
        )

    def test_strength_bounds(self) -> None:
        with pytest.raises(ValidationError):
            Signal(timestamp=T0, symbol="x", side=Side.BUY, strength=1.5)


def test_limit_order_needs_price() -> None:
    with pytest.raises(ValidationError, match="limit_price"):
        Order(
            order_id="o1",
            created_at=T0,
            symbol="x",
            side=Side.BUY,
            quantity=1,
            order_type=OrderType.LIMIT,
        )


def test_cost_breakdown_total_and_add() -> None:
    a = CostBreakdown(brokerage=20, stt=10, gst=3.6)
    b = CostBreakdown(brokerage=20, stamp_duty=1.5)
    assert a.total == pytest.approx(33.6)
    assert (a + b).total == pytest.approx(55.1)
    assert (a + b).brokerage == 40


def _trade(side: Side, entry: float, exit_: float, costs: float = 0.0) -> Trade:
    return Trade(
        trade_id="t1",
        symbol="NSE:TCS",
        segment=Segment.EQUITY,
        timeframe=Timeframe.H1,
        strategy="demo",
        side=side,
        quantity=10,
        entry_time=T0,
        entry_price=entry,
        exit_time=T1,
        exit_price=exit_,
        costs=CostBreakdown(brokerage=costs),
        exit_reason=ExitReason.SIGNAL,
        outcome=TradeOutcome.SUCCESS,
        bars_held=1,
    )


class TestTrade:
    def test_long_pnl(self) -> None:
        t = _trade(Side.BUY, 100, 110, costs=20)
        assert t.gross_pnl == 100
        assert t.net_pnl == 80
        assert t.return_pct == pytest.approx(8.0)

    def test_short_pnl(self) -> None:
        t = _trade(Side.SELL, 100, 90)
        assert t.gross_pnl == 100

    def test_exit_before_entry(self) -> None:
        with pytest.raises(ValidationError, match="exit_time"):
            Trade.model_validate(
                _trade(Side.BUY, 100, 110).model_dump() | {"exit_time": T0, "entry_time": T1}
            )


class TestBacktestConfig:
    def base(self, **kw: object) -> BacktestConfig:
        data: dict[str, object] = {
            "strategy": "sma_cross",
            "params": {"fast": 10, "slow": 30},
            "instruments": ("NSE:TCS", "NSE:INFY"),
            "timeframe": Timeframe.D1,
            "start": date(2020, 1, 1),
            "end": date(2024, 1, 1),
        }
        data.update(kw)
        return BacktestConfig.model_validate(data)

    def test_hash_is_stable_and_hex(self) -> None:
        h = self.base().config_hash()
        assert len(h) == 64
        assert h == self.base().config_hash()

    def test_hash_ignores_key_and_instrument_order(self) -> None:
        a = self.base(params={"fast": 10, "slow": 30})
        b = self.base(params={"slow": 30, "fast": 10}, instruments=("NSE:INFY", "NSE:TCS"))
        assert a.config_hash() == b.config_hash()

    def test_hash_changes_with_any_value(self) -> None:
        h = self.base().config_hash()
        assert self.base(params={"fast": 11, "slow": 30}).config_hash() != h
        assert self.base(timeframe=Timeframe.H4).config_hash() != h
        assert self.base(seed=1).config_hash() != h
        assert self.base(cost_model="zero").config_hash() != h

    def test_hash_survives_json_round_trip(self) -> None:
        cfg = self.base()
        again = BacktestConfig.model_validate_json(cfg.model_dump_json())
        assert again.config_hash() == cfg.config_hash()

    def test_timeframe_from_string(self) -> None:
        assert self.base(timeframe="4H").timeframe is Timeframe.H4

    def test_end_before_start(self) -> None:
        with pytest.raises(ValidationError, match="end is before start"):
            self.base(start=date(2024, 1, 2), end=date(2024, 1, 1))

    def test_needs_instruments(self) -> None:
        with pytest.raises(ValidationError):
            self.base(instruments=())
