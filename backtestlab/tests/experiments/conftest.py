"""A small stored dataset for experiment tests: four symbols of synthetic 1H + 1D bars."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.store import ParquetStore
from backtestlab.sdk.testing import synthetic_h1
from backtestlab.settings import get_settings
from backtestlab.tests.mtf_fixtures import daily_from_h1

SYMBOLS = {"SUNPHARMA": 11, "CIPLA": 12, "TCS": 13, "INFY": 14}


@pytest.fixture
def exp_env(tmp_path: Path) -> Iterator[Path]:
    mp = pytest.MonkeyPatch()
    mp.setenv("DATA_DIR", str(tmp_path / "store"))
    mp.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    mp.delenv("RESULTS_DATABASE_URL", raising=False)
    mp.chdir(tmp_path)
    get_settings.cache_clear()
    s = get_settings()
    st = ParquetStore(s.candles_dir, MetaDB(s.database_path))
    for sym, seed in SYMBOLS.items():
        h1 = synthetic_h1(
            date(2022, 1, 3),
            date(2024, 6, 28),
            seed=seed,
            base=1500.0,
            cycle_bars=120,
            cycle_amp=0.08,
        )
        inst = Instrument(
            instrument_token=seed,
            tradingsymbol=sym,
            exchange=Exchange.NSE,
            segment=Segment.EQUITY,
        )
        st.write(inst, Timeframe.H1, h1)
        st.write(inst, Timeframe.D1, daily_from_h1(h1))
    yield tmp_path
    mp.undo()
    get_settings.cache_clear()


SPEC = """
experiment:
  name: smoke
  start: 2022-06-01
  end: 2024-06-28
  strategies:
    - name: sma_crossover
      grid: {{ fast: [5, 10], slow: [30, 50], ma: [sma, ema] }}
      constraints: ["fast < slow"]
    - name: rsi_mean_reversion
      params: {{ trend_length: 0 }}
      grid: {{ length: [7, 14], oversold: [25, 35] }}
  universes:
    - {{ name: pharma, symbols: [SUNPHARMA, CIPLA] }}
    - {{ name: it, symbols: [TCS, INFY] }}
  timeframes: [1D]
  search: {{ method: grid, objective: expectancy, min_trades: 5 }}
  split: {{ oos_fraction: 0.3 }}
  walk_forward: {{ in_sample_months: 12, out_of_sample_months: 4 }}
  monte_carlo: {{ runs: 200 }}
{extra}
"""


def write_spec(path: Path, extra: str = "") -> Path:
    path.write_text(SPEC.format(extra=extra))
    return path
