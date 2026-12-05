"""Phase 9 acceptance: several saved runs -> ``results leaderboard --group-by
industry,timeframe`` shows success rates, and every trade is queryable with its outcome."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.store import ParquetStore
from backtestlab.sdk.testing import synthetic_h1
from backtestlab.settings import get_settings
from backtestlab.tests.mtf_fixtures import daily_from_h1

runner = CliRunner()

SYMBOLS = {"SUNPHARMA": 11, "CIPLA": 12, "TCS": 13, "INFY": 14}
"""Two Healthcare and two IT names (industries come from the bundled NSE snapshots)."""


def _inst(sym: str, token: int) -> Instrument:
    return Instrument(
        instrument_token=token, tradingsymbol=sym, exchange=Exchange.NSE, segment=Segment.EQUITY
    )


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    tmp = tmp_path_factory.mktemp("results")
    mp = pytest.MonkeyPatch()
    mp.setenv("DATA_DIR", str(tmp / "store"))
    mp.setenv("DATABASE_URL", f"sqlite:///{tmp / 'store' / 'meta.db'}")
    mp.delenv("RESULTS_DATABASE_URL", raising=False)
    mp.chdir(tmp)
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
        inst = _inst(sym, seed)
        st.write(inst, Timeframe.H1, h1)
        st.write(inst, Timeframe.D1, daily_from_h1(h1))
    syms = list(SYMBOLS)
    for strat, extra in (
        ("rsi_mean_reversion", ["--set", "trend_length=0"]),
        ("sma_crossover", []),
    ):
        for tf in ("1D", "4H"):
            res = runner.invoke(
                app,
                ["backtest", "run", strat, *syms, "--tf", tf, "--from", "2022-06-01", *extra],
            )
            assert res.exit_code == 0, res.output
            assert "Saved run" in res.output
    yield tmp
    mp.undo()
    get_settings.cache_clear()


def _json(args: list[str]) -> object:
    res = runner.invoke(app, args)
    assert res.exit_code == 0, res.output
    return json.loads(res.output)


def test_runs_are_listed(env: Path) -> None:
    runs = _json(["results", "runs", "--json"])
    assert isinstance(runs, list)
    assert len(runs) == 4
    assert {r["status"] for r in runs} == {"COMPLETED"}
    assert {r["timeframe"] for r in runs} == {"1D", "4H"}
    r = runs[0]
    assert r["git_commit"]
    assert r["data_snapshot"]
    assert r["cost_profile"]["cost_model"] == "zerodha"
    assert r["outcome_classifier"] == "net_pnl"


def test_leaderboard_by_industry_and_timeframe(env: Path) -> None:
    res = runner.invoke(app, ["results", "leaderboard", "--group-by", "industry,timeframe"])
    assert res.exit_code == 0, res.output
    assert "success%" in res.output
    assert "95% CI" in res.output
    board = _json(["results", "leaderboard", "--group-by", "industry,timeframe", "--json"])
    assert isinstance(board, list)
    assert board
    assert {b["strategy"] for b in board} == {"rsi_mean_reversion", "sma_crossover"}
    assert {b["timeframe"] for b in board} == {"1D", "4H"}
    industries = {b["industry"] for b in board}
    assert "(none)" not in industries
    assert len(industries) == 2
    for b in board:
        decided = b["successes"] + b["failures"]
        if decided:
            assert b["success_rate"] == pytest.approx(100 * b["successes"] / decided)
            assert b["success_rate_low"] <= b["success_rate"] <= b["success_rate_high"]
        assert b["confidence"] in {"ok", "low confidence", "no trades"}


def test_question_which_strategy_on_industry_and_tf(env: Path) -> None:
    trades = _json(["results", "trades", "--limit", "0", "--json"])
    assert isinstance(trades, list)
    industry = next(t["industry"] for t in trades if t["symbol"] == "SUNPHARMA")
    board = _json(["results", "leaderboard", "--industry", industry, "--tf", "H4", "--json"])
    assert isinstance(board, list)
    assert {b["industry"] for b in board} == {industry}
    assert {b["timeframe"] for b in board} == {"4H"}
    res = runner.invoke(app, ["results", "leaderboard", "-g", "industry,timeframe", "--matrix"])
    assert res.exit_code == 0, res.output
    assert "rsi_mean_reversion" in res.output


def test_every_trade_has_an_outcome_and_is_filterable(env: Path) -> None:
    trades = _json(["results", "trades", "--json"])
    assert isinstance(trades, list)
    assert len(trades) > 20
    assert all(t["outcome"] in {"SUCCESS", "FAILURE", "BREAKEVEN"} for t in trades)
    for t in trades:
        want = "SUCCESS" if t["net_pnl"] > 0 else "FAILURE" if t["net_pnl"] < 0 else "BREAKEVEN"
        assert t["outcome"] == want
    wins = _json(["results", "trades", "--outcome", "success", "--tf", "1D", "--json"])
    assert isinstance(wins, list)
    assert wins
    assert all(t["outcome"] == "SUCCESS" and t["timeframe"] == "1D" for t in wins)
    one = _json(["results", "trades", "--symbol", "tcs", "--year", "2023", "--json"])
    assert isinstance(one, list)
    assert all(t["symbol"] == "TCS" and t["exit_time"].startswith("2023") for t in one)


def test_show_export_tearsheet(env: Path) -> None:
    runs = _json(["results", "runs", "--json"])
    assert isinstance(runs, list)
    rid = runs[0]["id"]
    res = runner.invoke(app, ["results", "show", rid[:6], "--by", "symbol"])
    assert res.exit_code == 0, res.output
    assert "SUCCESS RATE" in res.output
    assert "Profit factor" in res.output
    assert "By symbol" in res.output
    shown = _json(["results", "show", rid, "--json"])
    assert isinstance(shown, dict)
    m = shown["metrics"]
    for key in ("sharpe", "max_drawdown_pct", "cagr_pct", "expectancy", "benchmark_bh_return_pct"):
        assert key in m
    assert m["benchmark_index"] == "NIFTY 50" or m["benchmark_index"].startswith("NIFTY")

    out = env / "exp"
    res = runner.invoke(app, ["results", "export", rid, "--out", str(out)])
    assert res.exit_code == 0, res.output
    tr = pd.read_csv(out / f"{rid}_trades.csv")
    assert {"outcome", "industry", "r_multiple", "mae", "mfe"} <= set(tr.columns)
    res = runner.invoke(app, ["results", "export", rid, "-f", "xlsx", "--out", str(out)])
    assert res.exit_code == 0, res.output
    sheets = pd.ExcelFile(out / f"{rid}.xlsx").sheet_names
    assert {"run", "metrics", "trades", "equity"} <= set(sheets)

    res = runner.invoke(app, ["results", "trades", "--out", str(out / "all.xlsx")])
    assert res.exit_code == 0, res.output
    assert "by_industry" in pd.ExcelFile(out / "all.xlsx").sheet_names

    html = env / "ts.html"
    res = runner.invoke(app, ["results", "tearsheet", rid, "--out", str(html)])
    assert res.exit_code == 0, res.output
    text = html.read_text()
    assert "Success rate" in text
    assert "Plotly.newPlot('eq'" in text


def test_reclassify_changes_outcomes_and_metrics(env: Path) -> None:
    runs = _json(["results", "runs", "--json"])
    assert isinstance(runs, list)
    rid = runs[-1]["id"]
    before = _json(["results", "show", rid, "--json"])
    res = runner.invoke(
        app,
        [
            "results",
            "reclassify",
            rid,
            "--outcome",
            "return_within",
            "--outcome-set",
            "min_return_pct=50",
            "--outcome-set",
            "max_bars=1",
        ],
    )
    assert res.exit_code == 0, res.output
    after = _json(["results", "show", rid, "--json"])
    assert isinstance(before, dict)
    assert isinstance(after, dict)
    assert after["run"]["outcome_classifier"] == "return_within"
    assert after["metrics"]["successes"] == 0
    assert after["metrics"]["trades"] == before["metrics"]["trades"]
    assert after["metrics"]["benchmark_index"] == before["metrics"]["benchmark_index"]


def test_no_save_and_failed_runs(env: Path) -> None:
    n = len(_json(["results", "runs", "--json"]))  # type: ignore[arg-type]
    res = runner.invoke(app, ["backtest", "run", "sma_crossover", "TCS", "--no-save"])
    assert res.exit_code == 0, res.output
    assert len(_json(["results", "runs", "--json"])) == n  # type: ignore[arg-type]
    res = runner.invoke(app, ["backtest", "run", "rsi_mean_reversion", "TCS", "--outcome", "nope"])
    assert res.exit_code != 0
