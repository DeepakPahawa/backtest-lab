from __future__ import annotations

import sys
import textwrap
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from backtestlab.core import registry as reg
from backtestlab.core.bars import BarView
from backtestlab.core.interfaces import Params, Strategy, StrategyContext
from backtestlab.core.models import Signal
from backtestlab.core.registry import DuplicatePluginError, Registry, UnknownPluginError


class DemoParams(Params):
    fast: int = 10
    slow: int = 30


class Demo(Strategy[DemoParams]):
    params_model = DemoParams

    def prepare(self, bars: pd.DataFrame, ctx: StrategyContext) -> pd.DataFrame:
        return bars

    def on_bar(self, view: BarView, ctx: StrategyContext) -> Sequence[Signal]:
        return []


@pytest.fixture
def strategies() -> Registry[Strategy[Any]]:
    return Registry("strategies", Strategy)


def test_register_and_get(strategies: Registry[Strategy[Any]]) -> None:
    strategies.register("demo")(Demo)
    assert strategies.get("demo") is Demo
    assert Demo.name == "demo"
    assert "demo" in strategies
    assert strategies.names() == ["demo"]


def test_create_validates_params(strategies: Registry[Strategy[Any]]) -> None:
    strategies.add("demo", Demo)
    s = strategies.create("demo", {"fast": 5})
    assert isinstance(s, Demo)
    assert s.params == DemoParams(fast=5, slow=30)
    assert strategies.create("demo").params == DemoParams()
    with pytest.raises(ValidationError):
        strategies.create("demo", {"fast": "not-a-number"})
    with pytest.raises(ValidationError):
        strategies.create("demo", {"unknown": 1})


def test_duplicate_name_rejected(strategies: Registry[Strategy[Any]]) -> None:
    strategies.add("demo", Demo)
    strategies.add("demo", Demo)  # same class again is fine (idempotent)

    class Other(Demo):
        pass

    with pytest.raises(DuplicatePluginError, match="already registered"):
        strategies.add("demo", Other)


def test_unknown_lists_known(strategies: Registry[Strategy[Any]]) -> None:
    strategies.add("demo", Demo)
    with pytest.raises(UnknownPluginError, match="Known: demo"):
        strategies.get("nope")


def test_wrong_base_rejected(strategies: Registry[Strategy[Any]]) -> None:
    with pytest.raises(TypeError, match="not a Strategy"):
        strategies.add("x", int)  # type: ignore[arg-type]


def test_bad_name(strategies: Registry[Strategy[Any]]) -> None:
    with pytest.raises(ValueError, match="snake_case"):
        strategies.register("Bad-Name")


@pytest.fixture
def plugin_pkg(tmp_path: Path) -> Iterator[str]:
    """A throwaway package with one strategy file and one private helper."""
    pkg = tmp_path / "btl_fake_plugins"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "_helpers.py").write_text("raise RuntimeError('private modules must not be imported')")
    (pkg / "breakout.py").write_text(
        textwrap.dedent(
            """
            from backtestlab.core.interfaces import NoParams, Strategy
            from backtestlab.tests.core.test_registry import TARGET

            @TARGET.register("breakout")
            class Breakout(Strategy[NoParams]):
                def prepare(self, bars, ctx):
                    return bars

                def on_bar(self, view, ctx):
                    return []
            """
        )
    )
    sys.path.insert(0, str(tmp_path))
    yield "btl_fake_plugins"
    sys.path.remove(str(tmp_path))
    for mod in [m for m in sys.modules if m.startswith("btl_fake_plugins")]:
        del sys.modules[mod]


TARGET: Registry[Strategy[Any]] = Registry("strategies", Strategy)


def test_discovery_imports_one_file_plugins(plugin_pkg: str) -> None:
    TARGET.packages = (plugin_pkg,)
    TARGET._discovered = False
    assert TARGET.get("breakout").__name__ == "Breakout"
    assert TARGET.names() == ["breakout"]


def test_global_registries_discover_empty_packages() -> None:
    for r in (
        reg.strategies,
        reg.indicators,
        reg.patterns,
        reg.cost_models,
        reg.fill_models,
        reg.sizers,
    ):
        assert isinstance(r.names(), list)
