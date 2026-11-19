import pytest

from backtestlab.core.enums import TradeOutcome as O
from backtestlab.core.outcome import classify_outcome, success_rate


@pytest.mark.parametrize(
    ("pnl", "band", "expected"),
    [
        (10.0, 0.0, O.SUCCESS),
        (-0.01, 0.0, O.FAILURE),
        (0.0, 0.0, O.BREAKEVEN),
        (5.0, 5.0, O.BREAKEVEN),
        (-5.0, 5.0, O.BREAKEVEN),
        (5.01, 5.0, O.SUCCESS),
    ],
)
def test_classify(pnl: float, band: float, expected: O) -> None:
    assert classify_outcome(pnl, band) is expected


def test_negative_band() -> None:
    with pytest.raises(ValueError, match="breakeven_band"):
        classify_outcome(1.0, -1.0)


def test_success_rate_excludes_breakeven() -> None:
    assert success_rate([O.SUCCESS, O.SUCCESS, O.FAILURE, O.BREAKEVEN]) == pytest.approx(
        66.6667, 1e-4
    )
    assert success_rate([O.BREAKEVEN]) is None
    assert success_rate([]) is None
