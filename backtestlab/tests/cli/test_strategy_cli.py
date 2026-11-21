"""Acceptance: a new strategy is one file (or one YAML); it shows up in `strategy list` and
`strategy run` runs it straight away."""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.store import ParquetStore
from backtestlab.sdk.testing import synthetic_h1
from backtestlab.settings import get_settings
from backtestlab.tests.mtf_fixtures import RELIANCE, daily_from_h1

runner = CliRunner()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    monkeypatch.setenv("PLUGINS_DIR", str(plugins))
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    s = get_settings()
    st = ParquetStore(s.candles_dir, MetaDB(s.database_path))
    h1 = synthetic_h1(
        date(2022, 1, 3), date(2024, 6, 28), seed=3, base=2500.0, cycle_bars=300, cycle_amp=0.15
    )
    st.write(RELIANCE, Timeframe.H1, h1)
    st.write(RELIANCE, Timeframe.D1, daily_from_h1(h1))
    yield plugins
    get_settings.cache_clear()
    registry.remove_plugin_dir(plugins)
    for name in list(registry.strategies.names()):
        src = registry.strategies.source_file(name)
        if src is not None and Path(src).resolve().is_relative_to(tmp_path.resolve()):
            registry.strategies.unregister(name)


def invoke(*args: str, code: int = 0) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == code, result.output
    return result.output


def invoke_json(*args: str) -> Any:
    result = runner.invoke(app, [*args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_list_and_show(env: Path) -> None:
    out = invoke("strategy", "list")
    for name in (
        "sma_crossover",
        "rsi_mean_reversion",
        "price_vs_vwap",
        "mtf_trend_pullback",
        "pattern_breakout",
        "rsi_ema_pullback",
        "sma_crossover_option",
    ):
        assert name in out
    rows = {r["name"]: r for r in invoke_json("strategy", "list")}
    assert rows["rsi_ema_pullback"]["kind"] == "yaml"
    assert rows["mtf_trend_pullback"]["confirm_timeframes"] == ["1D", "1W"]
    assert "ATM weekly option" in rows["sma_crossover_option"]["execution"]
    show = invoke("strategy", "show", "rsi_ema_pullback")
    assert "entry_long:" in show
    assert "AtrStop(multiple=2.0" in show
    assert "search:" in show
    info = invoke_json("strategy", "show", "pattern_breakout")
    assert info["patterns"] == ["double_bottom", "inverse_head_and_shoulders"]
    invoke("strategy", "show", "nope", code=1)


def test_run_samples_on_stored_data(env: Path) -> None:
    out = invoke("strategy", "run", "rsi_ema_pullback", "RELIANCE", "--from", "2023-01-01")
    assert "rsi_ema_pullback on NSE:RELIANCE 4H" in out
    assert "trades" in out
    data = invoke_json(
        "strategy",
        "run",
        "sma_crossover",
        "RELIANCE",
        "--tf",
        "D1",
        "--set",
        "fast=5",
        "--set",
        "slow=20",
        "--set",
        "allow_short=true",
    )
    assert data["summary"]["trades"] > 0
    assert {t["side"] for t in data["trades"]} == {"LONG", "SHORT"}
    assert all(t["entry_time"] >= "2022" for t in data["trades"])
    bad = invoke("strategy", "run", "sma_crossover", "RELIANCE", "--set", "fast=90", code=1)
    assert "fast must be shorter" in bad
    missing = invoke("strategy", "run", "sma_crossover", "TCS", code=1)
    assert "backtestlab data fetch --symbols TCS --interval 1D" in missing


def test_run_with_derivative_execution_without_contracts_notes_it(env: Path) -> None:
    out = invoke(
        "strategy",
        "run",
        "sma_crossover",
        "RELIANCE",
        "--execute",
        "option",
        "--strike",
        "ATM+1",
        "--set",
        "fast=5",
        "--set",
        "slow=20",
    )
    assert "ATM+1 weekly option" in out
    assert "entry skipped" in out


def test_new_python_strategy_is_listed_and_runnable(env: Path) -> None:
    out = invoke("strategy", "new", "my_strategy")
    py = env / "my_strategy.py"
    assert f"Created {py}" in out
    assert (env / "tests" / "test_my_strategy.py").exists()
    config = Path.cwd() / "configs" / "my_strategy.yaml"
    assert config.exists()

    assert "my_strategy" in invoke("strategy", "list")
    run_out = invoke("strategy", "run", "my_strategy", "RELIANCE", "--tf", "D1")
    assert "my_strategy on NSE:RELIANCE 1D" in run_out
    assert "my_strategy on NSE:RELIANCE" in invoke("strategy", "run", "--config", str(config))

    # the generated test passes as generated
    spec = importlib.util.spec_from_file_location("gen_test", env / "tests" / "test_my_strategy.py")
    assert spec
    assert spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.test_my_strategy_is_registered()
    mod.test_my_strategy_runs_on_synthetic_bars()

    again = invoke("strategy", "new", "my_strategy", code=1)
    assert "already exists" in again


def test_new_yaml_strategy_is_listed_and_runnable(env: Path) -> None:
    invoke("strategy", "new", "my_rules", "--rules")
    path = env / "my_rules.yaml"
    assert path.exists()
    assert "OK: my_rules" in invoke("strategy", "validate", str(path))
    rows = {r["name"]: r for r in invoke_json("strategy", "list")}
    assert rows["my_rules"]["kind"] == "yaml"
    out = invoke("strategy", "run", "my_rules", "RELIANCE", "--set", "fast=10")
    assert "my_rules on NSE:RELIANCE 1D" in out


def test_one_hand_written_file_is_enough(env: Path) -> None:
    (env / "golden_cross.yaml").write_text(
        "timeframe: D1\nentry_long: crossover(SMA(50), SMA(200))\n"
        "exit_long: crossunder(SMA(50), SMA(200))\n"
    )
    assert "golden_cross" in invoke("strategy", "list")
    assert "golden_cross on NSE:RELIANCE 1D" in invoke(
        "strategy", "run", "golden_cross", "RELIANCE"
    )


def test_validate_reports_errors(env: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("timeframe: D1\nentry_long: 'EMA(20) >> close'\n")
    out = invoke("strategy", "validate", str(bad), code=1)
    assert "bad.yaml: entry_long: Unexpected '>'" in out
