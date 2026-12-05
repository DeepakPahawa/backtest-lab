"""Pure helpers of the dashboard (no Streamlit runtime needed)."""

import pandas as pd
import pytest

pytest.importorskip("plotly")

from backtestlab.dashboard import charts, state


def test_ts_drops_offset_so_ist_clock_shows() -> None:
    assert charts.ts("2024-06-03T09:15:00+05:30") == "2024-06-03T09:15:00"


def test_formatters() -> None:
    assert state.inr(None) == "-"
    assert state.inr(1_50_00_000) == "₹1.50 Cr"
    assert state.inr(-2_50_000) == "-₹2.50 L"
    assert state.inr(950) == "₹950"
    assert state.count(1234.0) == "1,234"
    assert state.fmt(None) == "-"
    assert state.fmt(1234.5678, 1, "%") == "1,234.6%"


def test_equity_and_heatmap_figures() -> None:
    pts = [
        {"time": "2024-01-01T00:00:00+05:30", "equity": 100.0, "drawdown_pct": 0.0},
        {"time": "2024-01-02T00:00:00+05:30", "equity": 95.0, "drawdown_pct": -5.0},
    ]
    assert len(charts.equity_fig(pts, 100.0).data) >= 2
    pivot = pd.DataFrame({"4H": [80.0, None]}, index=["IT", "Banks"])
    assert len(charts.heatmap_fig(pivot).data) == 1
    assert len(charts.heatmap_fig(pd.DataFrame()).data) == 0
