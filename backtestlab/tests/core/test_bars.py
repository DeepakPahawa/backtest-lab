import pandas as pd
import pytest

from backtestlab.core.bars import (
    BarValidationError,
    BarView,
    LookaheadError,
    bar_row,
    price_series,
    validate_bars,
)
from backtestlab.core.enums import PriceSource
from backtestlab.core.market import IST
from backtestlab.tests.conftest import make_bars


class TestValidate:
    def test_valid(self, bars: pd.DataFrame) -> None:
        assert validate_bars(bars) is bars

    def test_naive_index(self, bars: pd.DataFrame) -> None:
        with pytest.raises(BarValidationError, match="naive"):
            validate_bars(bars.tz_localize(None))

    def test_wrong_tz(self, bars: pd.DataFrame) -> None:
        with pytest.raises(BarValidationError, match="expected Asia/Kolkata"):
            validate_bars(bars.tz_convert("UTC"))

    def test_unsorted(self, bars: pd.DataFrame) -> None:
        with pytest.raises(BarValidationError, match="sorted"):
            validate_bars(bars.iloc[::-1])

    def test_duplicates(self, bars: pd.DataFrame) -> None:
        with pytest.raises(BarValidationError, match="duplicate"):
            validate_bars(pd.concat([bars.iloc[:2], bars.iloc[1:3]]))

    def test_missing_column(self, bars: pd.DataFrame) -> None:
        with pytest.raises(BarValidationError, match="volume"):
            validate_bars(bars.drop(columns="volume"))

    def test_nan(self, bars: pd.DataFrame) -> None:
        bars.loc[bars.index[3], "close"] = float("nan")
        with pytest.raises(BarValidationError, match="NaN"):
            validate_bars(bars)

    def test_high_below_body(self, bars: pd.DataFrame) -> None:
        bars.loc[bars.index[2], "high"] = 50.0
        with pytest.raises(BarValidationError, match="high <"):
            validate_bars(bars)

    def test_empty_frame_ok(self, bars: pd.DataFrame) -> None:
        validate_bars(bars.iloc[:0])


def test_price_sources() -> None:
    df = make_bars(1)
    o, h, lo, c = 99.5, 101.0, 99.0, 100.0
    expected = {
        PriceSource.OPEN: o,
        PriceSource.HIGH: h,
        PriceSource.LOW: lo,
        PriceSource.CLOSE: c,
        PriceSource.HL2: (h + lo) / 2,
        PriceSource.HLC3: (h + lo + c) / 3,
        PriceSource.OHLC4: (o + h + lo + c) / 4,
    }
    for src, val in expected.items():
        s = price_series(df, src)
        assert s.iloc[0] == pytest.approx(val), src
        assert s.name == src.value


class TestBarView:
    def test_cannot_see_future(self, bars: pd.DataFrame) -> None:
        v = BarView(bars, 4)
        assert len(v) == 5
        assert len(v.frame) == 5
        assert v.frame.index[-1] == bars.index[4]
        assert len(v.series("close")) == 5
        assert v["close"] == bars["close"].iat[4]
        assert v.value("close", ago=2) == bars["close"].iat[2]
        with pytest.raises(LookaheadError):
            v.value("close", ago=-1)
        with pytest.raises(LookaheadError):
            v.row(ago=-1)

    def test_before_first_bar(self, bars: pd.DataFrame) -> None:
        v = BarView(bars, 1)
        with pytest.raises(IndexError):
            v.value("close", ago=2)
        with pytest.raises(IndexError):
            v.row(ago=2)

    def test_frame_is_a_copy(self, bars: pd.DataFrame) -> None:
        v = BarView(bars, 3)
        f = v.frame
        f.iloc[0, 0] = -1.0
        assert bars.iloc[0, 0] != -1.0

    def test_out_of_range(self, bars: pd.DataFrame) -> None:
        with pytest.raises(IndexError):
            BarView(bars, len(bars))

    def test_timestamp_is_ist(self, bars: pd.DataFrame) -> None:
        ts = BarView(bars, 0).timestamp
        assert ts.utcoffset() == IST.utcoffset(ts)


def test_bar_row_oi_optional(bars: pd.DataFrame) -> None:
    assert bar_row(bars, 0).oi is None
    bars["oi"] = 5.0
    assert bar_row(bars, 0).oi == 5.0
