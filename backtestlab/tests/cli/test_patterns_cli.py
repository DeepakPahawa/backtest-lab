"""Acceptance: ``patterns scan --universe NIFTY50 --tf D1 --since 2024-01-01`` lists the
detected patterns, and ``patterns chart ID`` draws any of them."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.market import IST
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.calendar import load_calendar
from backtestlab.data.db import MetaDB
from backtestlab.data.store import ParquetStore
from backtestlab.settings import get_settings
from backtestlab.tests.mtf_fixtures import RELIANCE
from backtestlab.tests.patterns.synth import path

runner = CliRunner()

TCS = Instrument(
    instrument_token=2953217, tradingsymbol="TCS", exchange=Exchange.NSE, segment=Segment.EQUITY
)

# two double tops: one confirmed in 2023 (filtered out by --since), one in 2024
RELIANCE_SHAPE = [
    (0, 100),
    (30, 130),
    (45, 115),
    (60, 130),
    (85, 100),
    (115, 130),
    (130, 115),
    (145, 130),
    (170, 100),
    (200, 95),
]
TCS_SHAPE = [
    (0, 100),
    (100, 100),
    (120, 120),
    (130, 110),
    (145, 135),
    (160, 110),
    (175, 120),
    (200, 95),
]


def daily(waypoints: Sequence[tuple[int, float]]) -> pd.DataFrame:
    """The synthetic path laid on NSE sessions (Kite-style midnight labels)."""
    bars = path(waypoints)
    sessions = load_calendar().sessions(date(2023, 7, 3), date(2025, 12, 31))[: len(bars)]
    bars.index = pd.DatetimeIndex(
        [datetime.combine(d, time(0, 0), tzinfo=IST) for d in sessions]
    ).as_unit("ns")
    return bars


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ParquetStore]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    monkeypatch.delenv("PLUGINS_DIR", raising=False)
    get_settings.cache_clear()
    s = get_settings()
    st = ParquetStore(s.candles_dir, MetaDB(s.database_path))
    st.write(RELIANCE, Timeframe.D1, daily(RELIANCE_SHAPE))
    st.write(TCS, Timeframe.D1, daily(TCS_SHAPE))
    yield st
    get_settings.cache_clear()


def invoke(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def invoke_json(*args: str) -> object:
    """Parse stdout only: logs and warnings go to stderr."""
    result = runner.invoke(app, [*args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


SCAN = ("patterns", "scan", "--universe", "NIFTY50", "--tf", "D1", "--since", "2024-01-01")


def test_scan_lists_patterns_and_charts_open(store: ParquetStore, tmp_path: Path) -> None:
    out = invoke(*SCAN)  # the exact acceptance command, default params
    assert "on NIFTY50 1D since 2024-01-01 (2/" in out
    rows = [ln for ln in out.splitlines() if re.match(r"\s*\d+\s+\d{4}-\d\d-\d\d", ln)]
    assert any("RELIANCE" in r and "double_top" in r and "bearish" in r for r in rows), out
    assert any("TCS" in r and "head_and_shoulders" in r for r in rows), out
    assert all(r.split()[1] >= "2024-01-01" for r in rows)
    assert "backtestlab patterns chart ID" in out

    # every listed pattern can be charted
    ids = [int(r.split()[0]) for r in rows]
    for pid in ids[:3]:
        html = tmp_path / f"chart_{pid}.html"
        chart_out = invoke("patterns", "chart", str(pid), "--no-open", "--out", str(html))
        assert f"#{pid} " in chart_out
        assert html.exists()
        assert "plotly" in html.read_text()

    h_s = next(r for r in rows if "head_and_shoulders" in r)
    chart_out = invoke("patterns", "chart", h_s.split()[0], "--no-open")
    for label in ("left_shoulder", "head", "right_shoulder", "neckline"[:4]):
        assert label in chart_out
    default = Path(chart_out.strip().splitlines()[-1].removeprefix("Chart: "))
    assert default.parent == get_settings().data_dir / "charts"
    assert default.exists()


def test_scan_json_and_since_filter(store: ParquetStore) -> None:
    data: Any
    everything: Any
    data = invoke_json(*SCAN, "--set", "pivot_threshold_pct=3")
    tops = [
        p for p in data["patterns"] if p["pattern"] == "double_top" and p["symbol"] == "RELIANCE"
    ]
    assert len(tops) == 1
    assert tops[0]["timestamp"] >= "2024-01-01"
    assert tops[0]["direction"] == "SHORT"
    assert "INFY" in data["missing"]
    everything = invoke_json(
        "patterns",
        "scan",
        "-s",
        "RELIANCE",
        "--tf",
        "D1",
        "--set",
        "pivot_threshold_pct=3",
        "-p",
        "double_top",
        "--no-save",
    )
    assert len(everything["patterns"]) == 2  # without --since the 2023 one shows too
    assert everything["patterns"][0]["id"] is None


def test_stats_after_scan(store: ParquetStore) -> None:
    data: Any
    invoke(*SCAN, "--set", "pivot_threshold_pct=3")
    out = invoke("patterns", "stats", "--by", "pattern,timeframe")
    assert "double_top" in out
    assert "success_rate" in out
    data = invoke_json("patterns", "stats", "--by", "pattern,industry")
    assert {"pattern", "industry", "n", "success_rate"} <= set(data[0])


def test_candlestick_kind_and_errors(store: ParquetStore) -> None:
    out = invoke(*SCAN, "--kind", "candlestick", "--no-save")
    assert "pattern(s) on NIFTY50" in out
    bad = runner.invoke(app, [*SCAN, "--pattern", "nope"])
    assert bad.exit_code != 0
    assert "Unknown pattern" in bad.output
    bad = runner.invoke(app, [*SCAN, "--set", "colour=red"])
    assert bad.exit_code != 0
    missing = runner.invoke(app, ["patterns", "chart", "999", "--no-open"])
    assert missing.exit_code != 0
    assert "No pattern with ID 999" in missing.output


def test_list() -> None:
    out = invoke("patterns", "list")
    assert "chart patterns (20)" in out
    assert "candlestick patterns (15)" in out
    assert "head_and_shoulders" in out
    assert "morning_star" in out
    assert "tolerance_pct=2.0" in invoke("patterns", "list", "--params", "--kind", "chart")
