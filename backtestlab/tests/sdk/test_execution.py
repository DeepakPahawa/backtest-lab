"""Execution mapping: the same signals traded as the stock, its future or an option."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core.enums import Exchange, ExitReason, OptionType, Segment, Side
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.runner import RunResult, run_strategy
from backtestlab.sdk.execution import ExecutionError, ExecutionSpec, fno_name, mapper_for
from backtestlab.sdk.testing import SYNTH
from backtestlab.tests.sdk.helpers import Scripted, daily, exit_, long_, short_

D1 = Timeframe.D1
JAN, FEB = date(2024, 1, 25), date(2024, 2, 29)


def fut(expiry: date) -> Instrument:
    symbol = f"SYNTH{expiry:%y%b}FUT".upper()
    return Instrument(
        instrument_token=expiry.toordinal(),
        tradingsymbol=symbol,
        exchange=Exchange.NFO,
        segment=Segment.FUTURES,
        expiry=expiry,
        lot_size=50,
        underlying="SYNTH",
    )


def opt(strike: float, kind: OptionType, expiry: date = JAN) -> Instrument:
    return Instrument(
        instrument_token=int(strike * 10) + (1 if kind is OptionType.CE else 2),
        tradingsymbol=f"SYNTH{expiry:%y%b}{strike:g}{kind.value}".upper(),
        exchange=Exchange.NFO,
        segment=Segment.OPTIONS,
        expiry=expiry,
        strike=strike,
        option_type=kind,
        lot_size=25,
        underlying="SYNTH",
    )


class FakeResolver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, date]] = []

    def future(self, underlying: Instrument, on: date, which: str, roll: int) -> Instrument:
        self.calls.append((which, on))
        live = [e for e in (JAN, FEB) if e >= on]
        if not live:
            raise ExecutionError("no live future")
        return fut(live[{"near": 0, "next": 1}[which]])

    def option_chain(self, underlying: Instrument, on: date) -> Sequence[Instrument]:
        return [opt(k, t) for k in range(90, 115, 5) for t in OptionType]


def underlying_bars() -> pd.DataFrame:
    # 2024-01-01 onwards: rises 1/day
    return daily([(100.0 + i, 101.0 + i, 99.0 + i, 100.0 + i) for i in range(40)])


def bars_for(under: pd.DataFrame):  # type: ignore[no-untyped-def]
    def load(inst: Instrument, tf: Timeframe) -> pd.DataFrame | None:
        if inst.segment is Segment.FUTURES:
            out = under.copy()
            out[["open", "high", "low", "close"]] += 2.0  # premium
            return out[pd.DatetimeIndex(out.index).date <= inst.expiry]
        if inst.segment is Segment.OPTIONS:
            k, ce = inst.strike or 0, inst.option_type is OptionType.CE
            out = under.copy()
            for col in ("open", "high", "low", "close"):
                intrinsic = (out[col] - k) if ce else (k - out[col])
                out[col] = intrinsic.clip(lower=0) + 3.0
            return out[pd.DatetimeIndex(out.index).date <= inst.expiry]
        return None

    return load


def go(script: Any, spec: Any, **kw: Any) -> tuple[pd.DataFrame, RunResult]:
    under = underlying_bars()
    s = Scripted(script)
    res = run_strategy(
        s,
        SYNTH,
        {D1: under},
        timeframe=D1,
        execution=spec,
        resolver=kw.pop("resolver", FakeResolver()),
        bars_for=bars_for(under),
        **kw,
    )
    return under, res


def test_spec_parsing() -> None:
    assert ExecutionSpec.parse(None).type == "same"
    assert ExecutionSpec.parse("Future").type == "future"
    spec = ExecutionSpec.parse({"type": "option", "strike": "ATM+1", "expiry": "monthly"})
    assert "ATM+1 monthly option" in spec.describe()
    with pytest.raises(ValidationError):
        ExecutionSpec.parse("swap")
    with pytest.raises(ValidationError):
        ExecutionSpec.parse({"type": "option", "lots": 0})


def test_same_instrument_is_the_default() -> None:
    _, res = go({2: long_(), 5: exit_()}, None)
    (t,) = res.trades
    assert t.instrument == SYNTH.key
    assert t.segment is Segment.EQUITY


def test_future_trades_the_contract_with_its_own_prices() -> None:
    under, res = go({2: long_(), 5: exit_()}, "future")
    (t,) = res.trades
    assert t.instrument == "NFO:SYNTH24JANFUT"
    assert t.segment is Segment.FUTURES
    assert t.quantity == 50
    assert t.entry_price == under["open"].iloc[3] + 2  # future's own open
    assert t.exit_price == under["open"].iloc[6] + 2
    assert t.gross_pnl == pytest.approx(3 * 50)
    assert any("near future" in n for n in res.notes)


def test_future_is_closed_at_expiry() -> None:
    under, res = go({15: long_()}, {"type": "future", "which": "near"})
    t = res.trades[0]
    assert t.exit_reason is ExitReason.EXPIRY
    assert t.exit_time.date() == JAN
    assert t.exit_price == under.loc[pd.DatetimeIndex(under.index).date == JAN, "close"].iloc[0] + 2


def test_option_buying_maps_short_signals_to_puts() -> None:
    under, res = go({4: short_(), 8: exit_()}, {"type": "option", "strike": "ATM"})
    (t,) = res.trades
    spot = under["open"].iloc[5]  # 105 -> ATM 105
    assert t.instrument == "NFO:SYNTH24JAN105PE"
    assert t.side is Side.LONG
    assert t.quantity == 25
    assert t.entry_price == max(105 - spot, 0) + 3


def test_option_selling_and_strike_offsets() -> None:
    _, res = go(
        {4: long_(), 8: exit_()},
        {"type": "option", "strike": "ATM-1", "option_side": "sell", "lots": 2},
    )
    (t,) = res.trades
    assert t.instrument == "NFO:SYNTH24JAN100PE"  # long signal -> write the PE one strike below
    assert t.side is Side.SHORT
    assert t.quantity == 50


def test_stop_on_the_signal_series_prices_at_the_contract_close() -> None:
    under = daily(
        [
            *[(100.0, 101.0, 99.0, 100.0)] * 4,
            (100.0, 101.0, 90.0, 92.0),
            *[(92.0, 93.0, 91.0, 92.0)] * 3,
        ]
    )
    s = Scripted({1: long_(stop_loss=95.0)})
    res = run_strategy(
        s,
        SYNTH,
        {D1: under},
        timeframe=D1,
        execution="future",
        resolver=FakeResolver(),
        bars_for=bars_for(under),
    )
    (t,) = res.trades
    assert t.exit_reason is ExitReason.STOP_LOSS
    assert t.exit_price == 94.0  # the future's close (92 + 2), not the underlying level


def test_entries_without_a_resolver_or_bars_are_skipped_with_a_note() -> None:
    _, res = go({2: long_()}, "future", resolver=None)
    assert not res.trades
    assert "instrument master" in res.notes[0]
    under = underlying_bars()
    res2 = run_strategy(
        Scripted({2: long_()}),
        SYNTH,
        {D1: under},
        timeframe=D1,
        execution="future",
        resolver=FakeResolver(),
        bars_for=lambda i, t: None,
    )
    assert not res2.trades
    assert "no 1D bars" in res2.notes[0]


def test_mapper_for_and_fno_name() -> None:
    from backtestlab.sdk.execution import FutureMapper, OptionMapper, SameInstrumentMapper

    assert isinstance(mapper_for("same"), SameInstrumentMapper)
    assert isinstance(mapper_for("future"), FutureMapper)
    assert isinstance(mapper_for({"type": "option"}), OptionMapper)
    nifty = Instrument(
        instrument_token=256265,
        tradingsymbol="NIFTY 50",
        exchange=Exchange.NSE,
        segment=Segment.INDEX,
    )
    assert fno_name(nifty) == "NIFTY"
    assert fno_name(SYNTH) == "SYNTH"
