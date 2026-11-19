from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core.bars import BarView
from backtestlab.core.enums import Exchange, Segment, Side, SignalAction
from backtestlab.core.interfaces import (
    DataSource,
    IndicatorRequirement,
    NoParams,
    PatternDetector,
    PatternEvent,
    Strategy,
    StrategyContext,
)
from backtestlab.core.market import IST
from backtestlab.core.models import Instrument, Signal
from backtestlab.core.timeframe import Timeframe
from backtestlab.tests.conftest import make_bars

TCS = Instrument(
    instrument_token=2953217, tradingsymbol="TCS", exchange=Exchange.NSE, segment=Segment.EQUITY
)


class UpBar(PatternDetector[NoParams]):
    def detect(self, bars: pd.DataFrame) -> list[PatternEvent]:
        up = bars[bars["close"] > bars["open"]]
        return [
            PatternEvent(pattern="up_bar", timestamp=ts.to_pydatetime(), direction=Side.LONG)
            for ts in up.index
        ]


def test_pattern_events_to_series() -> None:
    bars = make_bars(4)
    events = UpBar().detect(bars)
    assert len(events) == 4
    events.append(PatternEvent(pattern="doji", timestamp=events[0].timestamp))  # neutral
    events.append(
        PatternEvent(
            pattern="down",
            timestamp=events[1].timestamp,
            direction=Side.SHORT,
        )
    )
    s = PatternDetector.to_series(events, pd.DatetimeIndex(bars.index))
    assert s.dtype == "int8"
    assert s.tolist() == [1, -1, 1, 1]


def test_pattern_event_validation() -> None:
    with pytest.raises(ValidationError, match="no timezone"):
        PatternEvent(pattern="x", timestamp=datetime(2024, 1, 1))  # noqa: DTZ001
    with pytest.raises(ValidationError):
        PatternEvent(pattern="x", timestamp=datetime(2024, 1, 1, tzinfo=IST), confidence=2)


class Crossy(Strategy[NoParams]):
    def required_timeframes(self) -> tuple[Timeframe, ...]:
        return (Timeframe.D1,)

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        return (IndicatorRequirement("sma", {"period": 20}, alias="sma20"),)

    def on_init(self, ctx: StrategyContext) -> None:
        ctx.state["inits"] = ctx.state.get("inits", 0) + 1

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if ctx.bar["close"] > ctx.bar.value("close", ago=1):
            return [
                Signal(
                    timestamp=ctx.bar.timestamp,
                    instrument=ctx.instrument.key,
                    action=SignalAction.ENTER_LONG,
                )
            ]
        return []


def test_strategy_lifecycle() -> None:
    s = Crossy()
    bars = s.prepare(make_bars(5))
    ctx = StrategyContext(instrument=TCS, timeframe=Timeframe.M15)
    s.on_init(ctx)
    assert ctx.state["inits"] == 1
    with pytest.raises(RuntimeError, match="before the engine set a view"):
        s.on_bar(ctx)
    ctx.view = BarView(bars, 3)
    (sig,) = s.on_bar(ctx)
    assert sig.instrument == "NSE:TCS"
    assert sig.timestamp == bars.index[3]
    assert ctx.is_flat
    assert s.required_timeframes() == (Timeframe.D1,)
    assert s.required_indicators()[0].column == "sma20"
    assert IndicatorRequirement("rsi").column == "rsi"


def test_strategy_defaults() -> None:
    class Minimal(Strategy[NoParams]):
        def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
            return []

    m = Minimal()
    bars = make_bars(3)
    assert m.prepare(bars) is bars
    assert m.required_timeframes() == ()
    assert m.required_indicators() == ()
    assert m.warmup_bars() == 0
    assert m.version == "1.0.0"


class FakeSource(DataSource[NoParams]):
    def get_instruments(self, exchange: Exchange | None = None) -> list[Instrument]:
        return [TCS] if exchange in (None, Exchange.NSE) else []

    def get_history(
        self, instrument: Instrument, timeframe: Timeframe, start: datetime, end: datetime
    ) -> pd.DataFrame:
        bars = make_bars(10)
        return bars.loc[start:end]


def test_data_source_contract() -> None:
    src = FakeSource()
    assert src.get_instruments() == [TCS]
    assert src.get_instruments(Exchange.BSE) == []
    assert src.supports(Timeframe.M1)
    bars = src.get_history(
        TCS,
        Timeframe.M15,
        datetime(2024, 1, 1, 9, 30, tzinfo=IST),
        datetime(2024, 1, 1, 10, 0, tzinfo=IST),
    )
    assert len(bars) == 3


def test_abstract_plugins_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        DataSource()  # type: ignore[abstract]
