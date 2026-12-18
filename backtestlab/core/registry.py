"""Plugin registries with automatic discovery.

Each plugin kind has one registry. A plugin registers itself with a decorator::

    @register_strategy("sma_cross")
    class SmaCross(Strategy[SmaCrossParams]): ...

On first lookup a registry finds plugins in three places:

1. every module in its built-in packages (e.g. ``backtestlab.strategies``);
2. every ``*.py`` file / package in the external plugin directories added with
   :func:`add_plugin_dir` (the CLI and API add ``settings.plugins_dir``);
3. Python entry points in the group ``backtestlab.<kind>`` (e.g. ``backtestlab.strategies``),
   so installed packages can ship plugins. An entry point may name a class (registered under
   the entry point's name) or a module (whose decorators register its plugins).

Modules whose name starts with ``_`` are skipped. Adding a plugin never requires touching the
engine.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import pkgutil
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from backtestlab.core.interfaces import (
    CostModel,
    DataSource,
    FillModel,
    Indicator,
    OutcomeClassifier,
    PatternDetector,
    Plugin,
    PositionSizer,
    SlippageModel,
    Strategy,
)

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class RegistryError(LookupError):
    pass


class DuplicatePluginError(RegistryError):
    pass


class UnknownPluginError(RegistryError):
    pass


class PluginLoadError(RegistryError):
    """A plugin module could not be imported during discovery."""


@dataclass(frozen=True, slots=True)
class PluginInfo:
    """What the API/UI needs to list a plugin and render its config form."""

    kind: str
    name: str
    qualname: str
    version: str
    summary: str
    params_schema: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "qualname": self.qualname,
            "version": self.version,
            "summary": self.summary,
            "params_schema": self.params_schema,
        }


class Registry[T]:
    """Name -> plugin class map for one plugin kind."""

    def __init__(self, kind: str, base: type[Any], packages: tuple[str, ...] = ()) -> None:
        self.kind = kind
        self.base = base
        self.packages = packages
        self.entry_point_group = f"backtestlab.{kind}"
        self._items: dict[str, type[T]] = {}
        self._discovered = False
        self.file_loaders: dict[str, Callable[[Path], None]] = {}
        """Non-Python plugin files by suffix (``.yaml`` rule strategies): each matching file in
        the built-in package dirs and plugin dirs is passed to its loader on discovery."""
        self._sources: dict[str, Path] = {}
        self._aliases: dict[str, str] = {}
        """Retired names -> current name, so saved configs and live settings keep working."""

    def add_file_loader(self, suffixes: tuple[str, ...], loader: Callable[[Path], None]) -> None:
        for suffix in suffixes:
            self.file_loaders[suffix.lower()] = loader

    def source_file(self, name: str) -> Path | None:
        """The file a plugin was loaded from (its module file, or a YAML file)."""
        cls = self.get(name)
        if name in self._sources:
            return self._sources[name]
        mod = sys.modules.get(cls.__module__)
        path = getattr(mod, "__file__", None)
        return Path(path) if path else None

    @property
    def label(self) -> str:
        """Singular, human name for messages ("strategy", "cost model")."""
        return _SINGULAR.get(self.kind, self.kind).replace("_", " ")

    # ---------------------------------------------------------------- registration

    def register(self, name: str) -> Callable[[type[T]], type[T]]:
        _check_name(name)

        def decorator(cls: type[T]) -> type[T]:
            self.add(name, cls)
            return cls

        return decorator

    def add(self, name: str, cls: type[T]) -> None:
        _check_name(name)
        if not (isinstance(cls, type) and issubclass(cls, self.base)):
            raise TypeError(
                f"{cls!r} is not a {self.base.__name__}; cannot register as a {self.label}"
            )
        if getattr(cls, "__abstractmethods__", None):
            missing = ", ".join(sorted(cast(Any, cls).__abstractmethods__))
            raise TypeError(f"{_qualname(cls)} is abstract (missing: {missing})")
        existing = self._items.get(name)
        if existing is not None and _qualname(existing) != _qualname(cls):
            raise DuplicatePluginError(
                f"{self.label} {name!r} is already registered by {_qualname(existing)}; "
                f"cannot register {_qualname(cls)}"
            )
        cast(Any, cls).name = name
        self._items[name] = cls

    def add_from_file(self, name: str, cls: type[T], path: Path) -> None:
        """Register ``cls`` built from a non-Python file (re-loading the same file replaces it;
        another file using the same name is a duplicate)."""
        path = path.resolve()
        prev = self._sources.get(name)
        if prev is not None and prev != path:
            raise DuplicatePluginError(
                f"{self.label} {name!r} is already defined in {prev}; cannot define it again "
                f"in {path}"
            )
        if prev is None and name in self._items:
            raise DuplicatePluginError(
                f"{self.label} {name!r} is already registered by {_qualname(self._items[name])}; "
                f"cannot define it again in {path}"
            )
        self._items.pop(name, None)
        self.add(name, cls)
        self._sources[name] = path

    def add_alias(self, alias: str, target: str) -> None:
        """Make ``alias`` resolve to the plugin ``target`` (hidden from :meth:`names`)."""
        _check_name(alias)
        if alias in self._items:
            raise DuplicatePluginError(
                f"{self.label} {alias!r} is a real plugin; it cannot also be an alias of {target!r}"
            )
        prev = self._aliases.get(alias)
        if prev is not None and prev != target:
            raise DuplicatePluginError(f"alias {alias!r} already points at {prev!r}")
        self._aliases[alias] = target

    def aliases_of(self, name: str) -> list[str]:
        self.discover()
        return sorted(a for a, t in self._aliases.items() if t == name)

    def unregister(self, name: str) -> None:
        self._items.pop(name, None)
        self._sources.pop(name, None)
        self._aliases = {a: t for a, t in self._aliases.items() if t != name}

    def clear(self) -> None:
        """Forget all plugins and force re-discovery on next lookup (for tests)."""
        self._items.clear()
        self._sources.clear()
        self._aliases.clear()
        self._discovered = False

    # ---------------------------------------------------------------- discovery

    def discover(self, *, force: bool = False) -> None:
        """Import built-in packages and plugin dirs, then load this kind's entry points."""
        if self._discovered and not force:
            return
        for pkg_name in self.packages:
            pkg = _import_package_tree(pkg_name)
            if self.file_loaders:
                for d in getattr(pkg, "__path__", []):
                    self._load_files(Path(d))
        load_plugin_dirs()
        if self.file_loaders:
            for d in _plugin_dirs:
                self._load_files(d)
        for ep in entry_points(group=self.entry_point_group):
            try:
                obj = ep.load()
            except Exception as exc:
                raise PluginLoadError(
                    f"Entry point {ep.name!r} in {self.entry_point_group} ({ep.value}) "
                    f"failed to load: {exc}"
                ) from exc
            if isinstance(obj, type) and ep.name not in self._items:
                self.add(ep.name, cast(type[T], obj))
        self._discovered = True

    def _load_files(self, directory: Path) -> None:
        for entry in sorted(directory.iterdir()):
            if entry.name.startswith(("_", ".")) or not entry.is_file():
                continue
            loader = self.file_loaders.get(entry.suffix.lower())
            if loader is None:
                continue
            try:
                loader(entry)
            except RegistryError:
                raise
            except Exception as exc:
                raise PluginLoadError(f"Plugin file {entry} failed to load: {exc}") from exc

    # ---------------------------------------------------------------- lookup

    def get(self, name: str) -> type[T]:
        if name not in self._items and name not in self._aliases:
            self.discover()
        name = self._aliases.get(name, name)
        try:
            return self._items[name]
        except KeyError:
            known = ", ".join(sorted(self._items)) or "none registered"
            raise UnknownPluginError(f"Unknown {self.label} {name!r}. Available: {known}") from None

    def create(self, name: str, params: Mapping[str, Any] | None = None) -> T:
        """Instantiate a plugin from untrusted config, validating its params."""
        cls = self.get(name)
        factory = getattr(cls, "from_config", None)
        if factory is not None:
            return cast(T, factory(params))
        return cast(T, cast(Any, cls)(**dict(params or {})))

    def names(self) -> list[str]:
        self.discover()
        return sorted(self._items)

    def describe(self, name: str) -> PluginInfo:
        cls = cast(type[Plugin[Any]], self.get(name))
        return PluginInfo(
            kind=self.kind,
            name=name,
            qualname=_qualname(cls),
            version=cls.version,
            summary=cls.summary(),
            params_schema=cls.params_schema(),
        )

    def describe_all(self) -> list[PluginInfo]:
        return [self.describe(n) for n in self.names()]

    def __contains__(self, name: object) -> bool:
        self.discover()
        return name in self._items or name in self._aliases

    def __iter__(self) -> Iterator[str]:
        return iter(self.names())

    def __len__(self) -> int:
        return len(self.names())

    def __repr__(self) -> str:
        return f"Registry({self.kind!r}, {len(self._items)} registered)"


# --------------------------------------------------------------------------- helpers


def _check_name(name: str) -> None:
    if not _NAME_RE.match(name):
        raise ValueError(f"Plugin name {name!r} must be snake_case (a-z, 0-9, _)")


def _qualname(cls: type[Any]) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def _import(module_name: str) -> ModuleType:
    try:
        return importlib.import_module(module_name)
    except Exception as exc:
        raise PluginLoadError(f"Plugin module {module_name!r} failed to import: {exc}") from exc


def _import_package_tree(pkg_name: str) -> ModuleType:
    pkg = _import(pkg_name)
    for mod in pkgutil.walk_packages(getattr(pkg, "__path__", []), prefix=f"{pkg_name}."):
        if not any(part.startswith("_") for part in mod.name.split(".")):
            _import(mod.name)
    return pkg


# --------------------------------------------------------------------------- plugin dirs

_plugin_dirs: list[Path] = []
_loaded_files: set[Path] = set()


def add_plugin_dir(path: str | Path) -> None:
    """Add a directory of external plugins. Its files are imported on the next lookup."""
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        raise PluginLoadError(f"Plugin directory {p} does not exist")
    if p not in _plugin_dirs:
        _plugin_dirs.append(p)
        for r in REGISTRIES.values():
            r._discovered = False


def plugin_dirs() -> tuple[Path, ...]:
    return tuple(_plugin_dirs)


def remove_plugin_dir(path: str | Path) -> None:
    p = Path(path).expanduser().resolve()
    if p in _plugin_dirs:
        _plugin_dirs.remove(p)


def load_plugin_dirs() -> None:
    """Import every public ``*.py`` file and package in the plugin dirs (once each)."""
    for d in _plugin_dirs:
        ns = "backtestlab_ext_" + hashlib.sha1(str(d).encode()).hexdigest()[:10]
        for entry in sorted(d.iterdir()):
            if entry.name.startswith(("_", ".")):
                continue
            if entry.is_file() and entry.suffix == ".py":
                target, mod_name = entry, f"{ns}_{entry.stem}"
            elif entry.is_dir() and (entry / "__init__.py").is_file():
                target, mod_name = entry / "__init__.py", f"{ns}_{entry.name}"
            else:
                continue
            if target in _loaded_files:
                continue
            _load_file(target, mod_name, is_package=entry.is_dir())
            _loaded_files.add(target)


def _load_file(path: Path, module_name: str, *, is_package: bool) -> None:
    spec = importlib.util.spec_from_file_location(
        module_name,
        path,
        submodule_search_locations=[str(path.parent)] if is_package else None,
    )
    if spec is None or spec.loader is None:
        raise PluginLoadError(f"Cannot load plugin file {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(module_name, None)
        raise PluginLoadError(f"Plugin file {path} failed to import: {exc}") from exc


# --------------------------------------------------------------------------- registries

_SINGULAR = {
    "strategies": "strategy",
    "indicators": "indicator",
    "patterns": "pattern",
    "cost_models": "cost_model",
    "slippage_models": "slippage_model",
    "fill_models": "fill_model",
    "sizers": "sizer",
    "outcome_classifiers": "outcome_classifier",
    "data_sources": "data_source",
}

strategies: Registry[Strategy[Any]] = Registry("strategies", Strategy, ("backtestlab.strategies",))
indicators: Registry[Indicator[Any]] = Registry(
    "indicators", Indicator, ("backtestlab.indicators",)
)
patterns: Registry[PatternDetector[Any]] = Registry(
    "patterns", PatternDetector, ("backtestlab.patterns",)
)
cost_models: Registry[CostModel[Any]] = Registry(
    "cost_models", CostModel, ("backtestlab.engine.costs",)
)
slippage_models: Registry[SlippageModel[Any]] = Registry(
    "slippage_models", SlippageModel, ("backtestlab.engine.slippage",)
)
fill_models: Registry[FillModel[Any]] = Registry(
    "fill_models", FillModel, ("backtestlab.engine.fills",)
)
sizers: Registry[PositionSizer[Any]] = Registry(
    "sizers", PositionSizer, ("backtestlab.engine.sizing",)
)
outcome_classifiers: Registry[OutcomeClassifier[Any]] = Registry(
    "outcome_classifiers", OutcomeClassifier, ("backtestlab.engine.outcomes",)
)
data_sources: Registry[DataSource[Any]] = Registry(
    "data_sources", DataSource, ("backtestlab.data.sources",)
)

REGISTRIES: dict[str, Registry[Any]] = {
    r.kind: r
    for r in (
        strategies,
        indicators,
        patterns,
        cost_models,
        slippage_models,
        fill_models,
        sizers,
        outcome_classifiers,
        data_sources,
    )
}


def get_registry(kind: str) -> Registry[Any]:
    """Registry by kind; accepts plural or singular, with ``-`` or ``_`` ("cost-model")."""
    key = kind.strip().lower().replace("-", "_")
    singular_to_plural = {v: k for k, v in _SINGULAR.items()}
    key = singular_to_plural.get(key, key)
    try:
        return REGISTRIES[key]
    except KeyError:
        raise UnknownPluginError(
            f"Unknown plugin kind {kind!r}. Available: {', '.join(REGISTRIES)}"
        ) from None


def discover_all(*, force: bool = False) -> None:
    for r in REGISTRIES.values():
        r.discover(force=force)


def describe_all() -> dict[str, list[PluginInfo]]:
    """Every registered plugin, grouped by kind."""
    return {kind: r.describe_all() for kind, r in REGISTRIES.items()}


# --------------------------------------------------------------------------- typed shortcuts

register_strategy = strategies.register
register_indicator = indicators.register
register_pattern = patterns.register
register_cost_model = cost_models.register
register_slippage_model = slippage_models.register
register_fill_model = fill_models.register
register_sizer = sizers.register
register_outcome_classifier = outcome_classifiers.register
register_data_source = data_sources.register

get_strategy = strategies.get
get_indicator = indicators.get
get_pattern = patterns.get
get_cost_model = cost_models.get
get_slippage_model = slippage_models.get
get_fill_model = fill_models.get
get_sizer = sizers.get
get_outcome_classifier = outcome_classifiers.get
get_data_source = data_sources.get

list_strategies = strategies.names
list_indicators = indicators.names
list_patterns = patterns.names
list_cost_models = cost_models.names
list_slippage_models = slippage_models.names
list_fill_models = fill_models.names
list_sizers = sizers.names
list_outcome_classifiers = outcome_classifiers.names
list_data_sources = data_sources.names
