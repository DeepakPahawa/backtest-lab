from __future__ import annotations

import json
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core import registry
from backtestlab.settings import get_settings

runner = CliRunner()


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("PLUGINS_DIR", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_plugins_list_shows_every_kind() -> None:
    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0, result.output
    for kind in registry.REGISTRIES:
        assert kind in result.output
    assert "buy_and_hold" in result.output
    for name in ("zerodha", "next_open", "pct_equity", "fixed_risk", "atr"):
        assert name in result.output


def test_plugins_list_json_and_kind_filter() -> None:
    result = runner.invoke(app, ["plugins", "list", "--kind", "outcome-classifier", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert list(data) == ["outcome_classifiers"]
    net = next(p for p in data["outcome_classifiers"] if p["name"] == "net_pnl")
    assert "breakeven_band" in net["params_schema"]["properties"]


def test_plugins_list_unknown_kind() -> None:
    result = runner.invoke(app, ["plugins", "list", "--kind", "widgets"])
    assert result.exit_code != 0
    assert "Unknown plugin kind" in result.output


def test_plugins_show() -> None:
    result = runner.invoke(app, ["plugins", "show", "slippage_model", "fixed_bps"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["params_schema"]["properties"]["bps"]["default"] == 5.0


def test_plugins_show_unknown() -> None:
    result = runner.invoke(app, ["plugins", "show", "strategy", "nope"])
    assert result.exit_code == 1
    assert "Unknown strategy 'nope'" in result.output


def test_plugins_dir_option(tmp_path: Path) -> None:
    (tmp_path / "ext_strategy.py").write_text(
        textwrap.dedent(
            '''
            from backtestlab.core.interfaces import NoParams, Strategy
            from backtestlab.core.registry import register_strategy

            @register_strategy("cli_ext_demo")
            class CliExtDemo(Strategy[NoParams]):
                """Loaded from an external plugin dir."""

                def on_bar(self, ctx):
                    return []
            '''
        )
    )
    try:
        result = runner.invoke(app, ["--plugins-dir", str(tmp_path), "plugins", "list"])
        assert result.exit_code == 0, result.output
        assert "cli_ext_demo" in result.output
        assert "Loaded from an external plugin dir." in result.output
    finally:
        registry.remove_plugin_dir(tmp_path)
        registry.strategies.unregister("cli_ext_demo")
        for mod in [m for m in sys.modules if m.startswith("backtestlab_ext_")]:
            del sys.modules[mod]


def test_missing_plugins_dir(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--plugins-dir", str(tmp_path / "nope"), "plugins", "list"])
    assert result.exit_code != 0
    assert "does not exist" in result.output
