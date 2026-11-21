"""SMA / EMA / RSI / ATR against TA-Lib (dev dependency only) to within 1e-6."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from backtestlab.core.bars import price_series
from backtestlab.core.enums import PriceSource
from backtestlab.core.interfaces import Indicator
from backtestlab.core.market import IST_NAME
from backtestlab.core.registry import indicators
from backtestlab.indicators.atr import ATR
from backtestlab.indicators.ema import EMA
from backtestlab.indicators.rsi import RSI
from backtestlab.indicators.sma import SMA

talib = pytest.importorskip("talib")

TOL = 1e-6
LENGTHS = (1, 2, 5, 14, 50)
LENGTHS_NO_1 = LENGTHS[1:]  # TA-Lib needs period >= 2 for RSI/EMA/ATR


def random_bars(n: int = 600, seed: int = 11) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 2500.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, n)))
    open_ = np.r_[2500.0, close[:-1]] * (1 + rng.normal(0.0, 0.002, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0.0, 0.004, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0.0, 0.004, n)))
    idx = pd.date_range("2024-01-01 09:15", periods=n, freq="60min", tz=IST_NAME)
    vol = rng.integers(1_000, 100_000, n).astype(float)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol}, index=idx
    )


BARS = random_bars()


def check(ours: pd.Series, ref: np.ndarray) -> None:
    assert ours.index.equals(BARS.index)
    np.testing.assert_allclose(ours.to_numpy(), ref, rtol=0, atol=TOL, equal_nan=True)
    assert np.isnan(ours.to_numpy()).sum() == np.isnan(ref).sum()


def src(source: PriceSource) -> np.ndarray:
    return price_series(BARS, source).to_numpy(dtype=float)


@pytest.mark.parametrize("source", list(PriceSource))
@pytest.mark.parametrize("length", LENGTHS)
def test_sma_matches_talib(source: PriceSource, length: int) -> None:
    ours = SMA.from_config({"length": length, "source": source}).compute(BARS)
    check(ours, talib.SMA(src(source), timeperiod=length))


@pytest.mark.parametrize("source", list(PriceSource))
@pytest.mark.parametrize("length", LENGTHS_NO_1)
def test_ema_matches_talib(source: PriceSource, length: int) -> None:
    ours = EMA.from_config({"length": length, "source": source}).compute(BARS)
    check(ours, talib.EMA(src(source), timeperiod=length))


@pytest.mark.parametrize("source", list(PriceSource))
@pytest.mark.parametrize("length", LENGTHS_NO_1)
def test_rsi_matches_talib(source: PriceSource, length: int) -> None:
    ours = RSI.from_config({"length": length, "source": source}).compute(BARS)
    check(ours, talib.RSI(src(source), timeperiod=length))


@pytest.mark.parametrize("length", LENGTHS_NO_1)
def test_atr_matches_talib(length: int) -> None:
    ours = ATR.from_config({"length": length}).compute(BARS)
    h, lo, c = (BARS[k].to_numpy() for k in ("high", "low", "close"))
    check(ours, talib.ATR(h, lo, c, timeperiod=length))


def test_ema_is_sma_seeded() -> None:
    """The documented seeding choice: the first EMA equals the SMA of the first `length`."""
    ema = EMA.from_config({"length": 10}).compute(BARS)
    assert ema.iloc[9] == pytest.approx(BARS["close"].iloc[:10].mean())
    assert ema.iloc[:9].isna().all()


@pytest.mark.parametrize("name", ["sma", "ema", "rsi", "atr"])
@pytest.mark.parametrize("length", [3, 14])
def test_warmup_bars_property(name: str, length: int) -> None:
    ind: Indicator[Any] = indicators.get(name).from_config({"length": length})
    out = ind.compute(BARS)
    assert isinstance(ind.warmup_bars, int)
    assert out.iloc[: ind.warmup_bars].isna().all()
    assert out.iloc[ind.warmup_bars :].notna().all()


def test_short_history_is_all_nan() -> None:
    few = BARS.iloc[:5]
    for ind in (SMA.from_config({"length": 10}), EMA.from_config({"length": 10})):
        assert ind.compute(few).isna().all()
    assert RSI.from_config({"length": 5}).compute(few).isna().all()
    assert ATR.from_config({"length": 5}).compute(few).isna().all()


def test_indicators_are_causal() -> None:
    """Values up to bar t do not change when later bars are removed."""
    cut = 300
    for ind in (
        SMA.from_config({"length": 20}),
        EMA.from_config({"length": 20}),
        RSI.from_config({"length": 14}),
        ATR.from_config({"length": 14}),
    ):
        full = ind.compute(BARS).iloc[:cut]
        part = ind.compute(BARS.iloc[:cut])
        pd.testing.assert_series_equal(full, part)
