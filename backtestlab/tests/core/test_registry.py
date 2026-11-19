from __future__ import annotations

import sys
import textwrap
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from pydantic import Field, ValidationError

from backtestlab.core import registry as reg
from backtestlab.core.interfaces import (
    Indicator,
    NoParams,
    Params,
    Strategy,
    StrategyContext,
)
from backtestlab.core.models import Signal
from backtestlab.core.registry import (
    DuplicatePluginError,
    PluginLoadError,
    Registry,
    UnknownPluginError,
)


class DemoParams(Params):
    fast: int = Field(default=10, ge=1, description="Fast period")
    slow: int = 30


class Demo(Strategy[DemoParams]):
    """Demo strategy.

    Longer description that should not appear in the summary.
    """

    params_model = DemoParams
    version = "2.1.0"

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        return []


@pytest.fixture
def strategies() -> Registry[Strategy[Any]]:
    return Registry("strategies", Strategy)


# --------------------------------------------------------------------------- registration


def test_register_and_get(strategies: Registry[Strategy[Any]]) -> None:
    strategies.register("demo")(Demo)
    assert strategies.get("demo") is Demo
    assert Demo.name == "demo"
    assert "demo" in strategies
    assert strategies.names() == ["demo"]
    assert list(strategies) == ["demo"]
    assert len(strategies) == 1


def test_create_validates_params(strategies: Registry[Strategy[Any]]) -> None:
    strategies.add("demo", Demo)
    s = strategies.create("demo", {"fast": 5})
    assert isinstance(s, Demo)
    assert s.params == DemoParams(fast=5, slow=30)
    assert strategies.create("demo").params == DemoParams()
    with pytest.raises(ValidationError):
        strategies.create("demo", {"fast": "not-a-number"})
    with pytest.raises(ValidationError):
        strategies.create("demo", {"fast": 0})
    with pytest.raises(ValidationError):
        strategies.create("demo", {"unknown": 1})


def test_duplicate_name_rejected(strategies: Registry[Strategy[Any]]) -> None:
    strategies.add("demo", Demo)
    strategies.add("demo", Demo)  # same class again is fine (re-import is idempotent)

    class Other(Demo):
        pass

    with pytest.raises(DuplicatePluginError, match=r"already registered by .*Demo"):
        strategies.add("demo", Other)
    assert strategies.get("demo") is Demo


def test_same_class_under_two_names_is_allowed(strategies: Registry[Strategy[Any]]) -> None:
    class Twin(Demo):
        pass

    strategies.add("a", Twin)
    strategies.add("b", Twin)
    assert strategies.names() == ["a", "b"]


def test_unknown_lists_available(strategies: Registry[Strategy[Any]]) -> None:
    strategies.add("demo", Demo)
    with pytest.raises(UnknownPluginError, match=r"Unknown strategy 'nope'\. Available: demo"):
        strategies.get("nope")


def test_unknown_on_empty_registry(strategies: Registry[Strategy[Any]]) -> None:
    with pytest.raises(UnknownPluginError, match="none registered"):
        strategies.get("nope")


def test_unknown_is_a_lookup_error(strategies: Registry[Strategy[Any]]) -> None:
    with pytest.raises(LookupError):
        strategies.get("nope")


def test_wrong_base_rejected(strategies: Registry[Strategy[Any]]) -> None:
    with pytest.raises(TypeError, match="not a Strategy"):
        strategies.add("x", int)  # type: ignore[arg-type]

    class Ind(Indicator[NoParams]):
        def compute(self, bars: pd.DataFrame) -> pd.Series:
            return bars["close"]

    with pytest.raises(TypeError, match="not a Strategy"):
        strategies.add("ind", Ind)  # type: ignore[arg-type]


def test_abstract_class_rejected(strategies: Registry[Strategy[Any]]) -> None:
    class Incomplete(Strategy[NoParams]):
        pass

    with pytest.raises(TypeError, match=r"abstract \(missing: on_bar\)"):
        strategies.add("incomplete", Incomplete)  # type: ignore[type-abstract]


@pytest.mark.parametrize("name", ["Bad-Name", "1st", "", "has space", "CamelCase"])
def test_bad_name(strategies: Registry[Strategy[Any]], name: str) -> None:
    with pytest.raises(ValueError, match="snake_case"):
        strategies.register(name)


def test_unregister_and_clear(strategies: Registry[Strategy[Any]]) -> None:
    strategies.add("demo", Demo)
    strategies.unregister("demo")
    strategies.unregister("never-there")  # no error
    assert "demo" not in strategies
    strategies.add("demo", Demo)
    strategies.clear()
    assert strategies.names() == []


# --------------------------------------------------------------------------- schema / describe


def test_describe_exposes_param_schema(strategies: Registry[Strategy[Any]]) -> None:
    strategies.add("demo", Demo)
    info = strategies.describe("demo")
    assert info.kind == "strategies"
    assert info.name == "demo"
    assert info.version == "2.1.0"
    assert info.summary == "Demo strategy."
    assert info.qualname.endswith("Demo")
    props = info.params_schema["properties"]
    assert props["fast"] == {
        "default": 10,
        "description": "Fast period",
        "minimum": 1,
        "title": "Fast",
        "type": "integer",
    }
    assert info.params_schema["additionalProperties"] is False
    assert info.to_dict()["params_schema"] == info.params_schema


def test_summary_is_not_inherited(strategies: Registry[Strategy[Any]]) -> None:
    class Undocumented(Demo):
        pass

    strategies.add("undoc", Undocumented)
    assert strategies.describe("undoc").summary == ""


def test_no_params_schema_is_empty_object(strategies: Registry[Strategy[Any]]) -> None:
    class Bare(Strategy[NoParams]):
        def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
            return []

    strategies.add("bare", Bare)
    schema = strategies.describe("bare").params_schema
    assert schema["type"] == "object"
    assert schema["properties"] == {}


# --------------------------------------------------------------------------- package discovery

TARGET: Registry[Strategy[Any]] = Registry("strategies", Strategy)

PLUGIN_SRC = textwrap.dedent(
    """
    from backtestlab.core.interfaces import NoParams, Strategy
    from backtestlab.tests.core.test_registry import TARGET

    @TARGET.register("{name}")
    class {cls}(Strategy[NoParams]):
        def on_bar(self, ctx):
            return []
    """
)


@pytest.fixture
def target() -> Iterator[Registry[Strategy[Any]]]:
    TARGET.clear()
    TARGET.packages = ()
    yield TARGET
    TARGET.clear()
    TARGET.packages = ()


@pytest.fixture
def plugin_pkg(tmp_path: Path) -> Iterator[str]:
    """A throwaway package with one strategy file, a nested one, and private modules."""
    pkg = tmp_path / "btl_fake_plugins"
    (pkg / "nested").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "_helpers.py").write_text("raise RuntimeError('private modules must not be imported')")
    (pkg / "breakout.py").write_text(PLUGIN_SRC.format(name="breakout", cls="Breakout"))
    (pkg / "nested" / "__init__.py").write_text("")
    (pkg / "nested" / "momentum.py").write_text(PLUGIN_SRC.format(name="momentum", cls="Mom"))
    sys.path.insert(0, str(tmp_path))
    yield "btl_fake_plugins"
    sys.path.remove(str(tmp_path))
    for mod in [m for m in sys.modules if m.startswith("btl_fake_plugins")]:
        del sys.modules[mod]


def test_discovery_imports_package_tree(target: Registry[Strategy[Any]], plugin_pkg: str) -> None:
    target.packages = (plugin_pkg,)
    assert target.get("breakout").__name__ == "Breakout"
    assert target.names() == ["breakout", "momentum"]


def test_discovery_runs_once_unless_forced(
    target: Registry[Strategy[Any]], plugin_pkg: str, tmp_path: Path
) -> None:
    target.packages = (plugin_pkg,)
    assert target.names() == ["breakout", "momentum"]
    (tmp_path / plugin_pkg / "late.py").write_text(PLUGIN_SRC.format(name="late", cls="Late"))
    assert "late" not in target.names()
    target.discover(force=True)
    assert "late" in target.names()


def test_unknown_name_triggers_discovery(target: Registry[Strategy[Any]], plugin_pkg: str) -> None:
    target.packages = (plugin_pkg,)
    assert target._discovered is False
    target.get("breakout")
    assert target._discovered is True


def test_broken_module_gives_clear_error(
    target: Registry[Strategy[Any]], plugin_pkg: str, tmp_path: Path
) -> None:
    (tmp_path / plugin_pkg / "broken.py").write_text("import does_not_exist\n")
    target.packages = (plugin_pkg,)
    with pytest.raises(PluginLoadError, match=r"btl_fake_plugins\.broken.*does_not_exist"):
        target.names()
    assert target._discovered is False  # retried on next lookup, not silently skipped


# --------------------------------------------------------------------------- plugin dirs


@pytest.fixture
def plugin_dir(tmp_path: Path) -> Iterator[Path]:
    d = tmp_path / "my_plugins"
    d.mkdir()
    yield d
    reg.remove_plugin_dir(d)
    for mod in [m for m in sys.modules if m.startswith("backtestlab_ext_")]:
        del sys.modules[mod]


def test_plugin_dir_files_and_packages(target: Registry[Strategy[Any]], plugin_dir: Path) -> None:
    (plugin_dir / "swing.py").write_text(PLUGIN_SRC.format(name="swing", cls="Swing"))
    (plugin_dir / "_private.py").write_text("raise RuntimeError('must not import')")
    (plugin_dir / "notes.txt").write_text("ignored")
    pkg = plugin_dir / "suite"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(
        PLUGIN_SRC.format(name="suite_one", cls="One") + "\nfrom . import extra  # noqa\n"
    )
    (pkg / "extra.py").write_text(PLUGIN_SRC.format(name="suite_two", cls="Two"))

    reg.add_plugin_dir(plugin_dir)
    assert reg.plugin_dirs()[-1] == plugin_dir.resolve()
    assert target.names() == ["suite_one", "suite_two", "swing"]
    # loading again (e.g. another registry discovering) does not re-import / duplicate
    reg.load_plugin_dirs()
    assert target.names() == ["suite_one", "suite_two", "swing"]


def test_plugin_dir_must_exist(tmp_path: Path) -> None:
    with pytest.raises(PluginLoadError, match="does not exist"):
        reg.add_plugin_dir(tmp_path / "missing")


def test_plugin_dir_broken_file(target: Registry[Strategy[Any]], plugin_dir: Path) -> None:
    (plugin_dir / "oops.py").write_text("1 / 0\n")
    reg.add_plugin_dir(plugin_dir)
    with pytest.raises(PluginLoadError, match=r"oops\.py failed to import: division by zero"):
        target.names()


def test_plugin_dir_duplicate_of_builtin_is_rejected(plugin_dir: Path) -> None:
    (plugin_dir / "clash.py").write_text(
        textwrap.dedent(
            """
            from backtestlab.core.interfaces import NoParams, Strategy
            from backtestlab.core.registry import register_strategy

            @register_strategy("buy_and_hold")
            class Impostor(Strategy[NoParams]):
                def on_bar(self, ctx):
                    return []
            """
        )
    )
    reg.add_plugin_dir(plugin_dir)
    with pytest.raises(PluginLoadError, match="already registered"):
        reg.strategies.names()
    assert reg.strategies.get("buy_and_hold").__name__ == "BuyAndHold"


# --------------------------------------------------------------------------- entry points


@dataclass
class FakeEntryPoint:
    name: str
    value: str
    obj: object

    def load(self) -> object:
        if isinstance(self.obj, Exception):
            raise self.obj
        return self.obj


def test_entry_points(target: Registry[Strategy[Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    class FromPackage(Demo):
        pass

    seen: list[str] = []

    def fake_entry_points(*, group: str) -> list[FakeEntryPoint]:
        seen.append(group)
        return [
            FakeEntryPoint("from_pkg", "ext.mod:FromPackage", FromPackage),
            FakeEntryPoint("module_style", "ext.mod", sys),  # a module: ignored
        ]

    monkeypatch.setattr(reg, "entry_points", fake_entry_points)
    assert target.names() == ["from_pkg"]
    assert seen == ["backtestlab.strategies"]


def test_broken_entry_point(
    target: Registry[Strategy[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_entry_points(*, group: str) -> list[FakeEntryPoint]:
        return [FakeEntryPoint("bad", "ext.mod:Bad", ImportError("no module ext"))]

    monkeypatch.setattr(reg, "entry_points", fake_entry_points)
    with pytest.raises(PluginLoadError, match=r"Entry point 'bad'.*no module ext"):
        target.names()


# --------------------------------------------------------------------------- global registries


def test_all_kinds_present() -> None:
    assert set(reg.REGISTRIES) == {
        "strategies",
        "indicators",
        "patterns",
        "cost_models",
        "slippage_models",
        "fill_models",
        "sizers",
        "outcome_classifiers",
        "data_sources",
    }
    for r in reg.REGISTRIES.values():
        assert isinstance(r.names(), list)


def test_builtin_plugins_discovered() -> None:
    assert "buy_and_hold" in reg.list_strategies()
    assert {"net_pnl", "return_pct", "exit_reason"} <= set(reg.list_outcome_classifiers())
    assert {"none", "fixed_bps"} <= set(reg.list_slippage_models())


@pytest.mark.parametrize(
    ("alias", "kind"),
    [
        ("strategies", "strategies"),
        ("strategy", "strategies"),
        ("cost-model", "cost_models"),
        ("Outcome_Classifier", "outcome_classifiers"),
        ("data-sources", "data_sources"),
    ],
)
def test_get_registry_aliases(alias: str, kind: str) -> None:
    assert reg.get_registry(alias).kind == kind


def test_get_registry_unknown() -> None:
    with pytest.raises(UnknownPluginError, match="Unknown plugin kind 'widgets'"):
        reg.get_registry("widgets")


def test_typed_shortcuts_point_at_registries() -> None:
    assert reg.get_strategy("buy_and_hold") is reg.strategies.get("buy_and_hold")
    with pytest.raises(UnknownPluginError, match="Unknown outcome classifier 'nope'"):
        reg.get_outcome_classifier("nope")


def test_describe_all_groups_by_kind() -> None:
    everything = reg.describe_all()
    assert set(everything) == set(reg.REGISTRIES)
    names = [p.name for p in everything["outcome_classifiers"]]
    assert names == sorted(names)
