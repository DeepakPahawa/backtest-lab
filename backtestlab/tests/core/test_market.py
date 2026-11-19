from datetime import UTC, datetime

import pytest

from backtestlab.core.market import IST, NaiveDatetimeError, in_session, to_ist


def test_to_ist_converts() -> None:
    utc = datetime(2024, 1, 1, 3, 45, tzinfo=UTC)
    ist = to_ist(utc)
    assert ist.tzinfo is IST
    assert (ist.hour, ist.minute) == (9, 15)


def test_naive_rejected() -> None:
    with pytest.raises(NaiveDatetimeError):
        to_ist(datetime(2024, 1, 1, 9, 15))  # noqa: DTZ001


@pytest.mark.parametrize(
    ("hm", "inside"),
    [((9, 14), False), ((9, 15), True), ((12, 0), True), ((15, 30), True), ((15, 31), False)],
)
def test_in_session(hm: tuple[int, int], inside: bool) -> None:
    assert in_session(datetime(2024, 1, 1, *hm, tzinfo=IST)) is inside
