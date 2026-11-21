import pytest

from backtestlab.core.timeframe import Timeframe


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1H", Timeframe.H1),
        ("60minute", Timeframe.H1),
        ("4h", Timeframe.H4),
        ("1D", Timeframe.D1),
        ("1W", Timeframe.W1),
        ("1M", Timeframe.MN1),
        ("1m", Timeframe.M1),
        ("15min", Timeframe.M15),
        ("day", Timeframe.D1),
        ("H1", Timeframe.H1),
    ],
)
def test_parse(text: str, expected: Timeframe) -> None:
    assert Timeframe.parse(text) is expected


def test_parse_unknown() -> None:
    with pytest.raises(ValueError, match="Unknown timeframe"):
        Timeframe.parse("7H")


@pytest.mark.parametrize("text", ["2H", "2h", "H2"])
def test_2h_not_supported(text: str) -> None:
    with pytest.raises(ValueError, match="Unknown timeframe"):
        Timeframe.parse(text)


def test_1h_is_native() -> None:
    assert Timeframe.H1.is_native
    assert Timeframe.H1.base is Timeframe.H1
    assert Timeframe.H1.minutes == 60


def test_native_and_resampled() -> None:
    assert Timeframe.H1.kite_interval == "60minute"
    assert Timeframe.D1.kite_interval == "day"
    for tf, base in [
        (Timeframe.H4, Timeframe.H1),
        (Timeframe.W1, Timeframe.D1),
        (Timeframe.MN1, Timeframe.D1),
    ]:
        assert not tf.is_native
        assert tf.base is base
        assert base.is_native
    assert Timeframe.M15.base is Timeframe.M15


def test_intraday_minutes() -> None:
    assert Timeframe.H4.minutes == 240
    assert Timeframe.H1.is_intraday
    assert not Timeframe.D1.is_intraday
    with pytest.raises(ValueError, match="not an intraday"):
        _ = Timeframe.W1.minutes


def test_ordering() -> None:
    assert Timeframe.D1.is_higher_than(Timeframe.H4)
    assert Timeframe.MN1.is_higher_than(Timeframe.W1)
    assert not Timeframe.M5.is_higher_than(Timeframe.M15)
