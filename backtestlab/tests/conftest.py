from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pandas as pd
import pytest

from backtestlab.core.market import IST_NAME

BarFactory = Callable[..., pd.DataFrame]


def make_bars(n: int = 10, start: str = "2024-01-01 09:15", freq: str = "15min") -> pd.DataFrame:
    idx = pd.date_range(start, periods=n, freq=freq, tz=IST_NAME)
    close = 100.0 + np.arange(n, dtype=float)
    return pd.DataFrame(
        {
            "open": close - 0.5,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.full(n, 1000.0),
        },
        index=idx,
    )


@pytest.fixture
def bars() -> pd.DataFrame:
    return make_bars()


@pytest.fixture(autouse=True)
def browser_opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No test may open a real browser; the URLs a test would have opened are returned."""
    import webbrowser

    opened: list[str] = []

    def fake_open(url: str, *args: object, **kwargs: object) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(webbrowser, "open", fake_open)
    return opened
