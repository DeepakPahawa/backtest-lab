"""Demo data: loads without Kite, is marked as sample, and real fetches replace it."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.kite_fetcher import plan_ranges
from backtestlab.data.store import SAMPLE_SOURCE, ParquetStore
from backtestlab.sample import clear_sample, load_sample, sample_instrument
from backtestlab.settings import get_settings


def store(tmp_path: Path) -> ParquetStore:
    return ParquetStore(tmp_path / "candles", MetaDB(tmp_path / "meta.db"))


def test_load_writes_marked_series_deterministically(tmp_path: Path) -> None:
    s = store(tmp_path)
    rep = load_sample(s, ["TCS", "INFY"])
    assert rep.loaded == 2
    assert rep.bars_1d > 1000
    assert rep.bars_1h > rep.bars_1d * 5
    inst = sample_instrument("TCS")
    info = s.series_info(inst.key, Timeframe.D1)
    assert info is not None
    assert info.source == SAMPLE_SOURCE
    assert 9_000_000 <= inst.instrument_token < 9_900_000
    a = s.read(inst, Timeframe.D1)
    load_sample(s, ["TCS"])  # idempotent: same bars again
    pd.testing.assert_frame_equal(a, s.read(inst, Timeframe.D1))


def test_real_data_is_never_overwritten_by_sample(tmp_path: Path) -> None:
    s = store(tmp_path)
    inst = sample_instrument("TCS")
    load_sample(s, ["TCS"])
    bars = s.read(inst, Timeframe.D1).head(3)
    s.write(inst, Timeframe.D1, bars, source="kite")
    rep = load_sample(s, ["TCS", "INFY"])
    assert (rep.loaded, rep.skipped_real) == (1, ["TCS"])
    assert s.series_info(inst.key, Timeframe.D1).source == "kite"  # type: ignore[union-attr]


def test_a_real_fetch_replaces_sample_data_instead_of_merging(tmp_path: Path) -> None:
    s = store(tmp_path)
    inst = sample_instrument("TCS")
    load_sample(s, ["TCS"])
    start = datetime(2022, 1, 3, tzinfo=IST)
    end = datetime(2024, 12, 31, tzinfo=IST)
    assert plan_ranges(s, inst, Timeframe.D1, start, end) == [(start, end)]
    assert s.series_info(inst.key, Timeframe.D1) is None  # dropped
    assert s.read(inst, Timeframe.D1).empty
    # the H1 series is still sample until it is fetched too
    assert s.series_info(inst.key, Timeframe.H1) is not None


def test_clear_removes_only_sample_series(tmp_path: Path) -> None:
    s = store(tmp_path)
    load_sample(s, ["TCS", "INFY"])
    inst = sample_instrument("TCS")
    s.write(inst, Timeframe.W1, s.read(inst, Timeframe.D1).head(5), source="kite")
    assert clear_sample(s) == 4
    assert [i.timeframe for i in s.list_series()] == [Timeframe.W1]


def test_cli_sample_load_demo_and_clear(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'meta.db'}")
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    try:
        r = CliRunner()
        out = r.invoke(app, ["sample", "load", "--universe", "NIFTY50"])
        assert out.exit_code == 0, out.output
        assert "Sample data: 50 symbols" in out.output
        assert "sma_crossover: run" in out.output
        again = r.invoke(app, ["sample", "load", "--if-empty", "--no-demo"])
        assert "nothing to do" in again.output
        res = r.invoke(app, ["results", "leaderboard"])
        assert res.exit_code == 0, res.output
        assert "sma_crossover" in res.output
        assert "Removed 100 sample series" in r.invoke(app, ["sample", "clear"]).output
    finally:
        get_settings.cache_clear()
