"""Plugin registries with automatic discovery.

Each plugin kind has one registry. A plugin registers itself with a decorator::

    @strategies.register("sma_cross")
    class SmaCross(Strategy[SmaCrossParams]): ...

On first lookup the registry imports every module in its packages (e.g.
``backtestlab.strategies``) and loads entry points in the group ``backtestlab.<kind>``, so
external packages can ship plugins too. Adding a plugin never requires touching the engine.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import Callable, Iterator, Mapping
from importlib.metadata import entry_points
from typing import Any, cast

from backtestlab.core.interfaces import (
    CostModel,
    FillModel,
    Indicator,
    PatternDetector,
    PositionSizer,
    Strategy,
)

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class RegistryError(LookupError):
    pass


class DuplicatePluginError(RegistryError):
    pass


class UnknownPluginError(RegistryError):
    pass


class Registry[T]:
    """Name -> plugin class map for one plugin kind."""

    def __init__(self, kind: str, base: type[Any], packages: tuple[str, ...] = ()) -> None:
        self.kind = kind
        self.base = base
        self.packages = packages
        self.entry_point_group = f"backtestlab.{kind}"
        self._items: dict[str, type[T]] = {}
        self._discovered = False

    # ---------------------------------------------------------------- registration

    def register(self, name: str) -> Callable[[type[T]], type[T]]:
        if not _NAME_RE.match(name):
            raise ValueError(f"Plugin name {name!r} must be snake_case (a-z, 0-9, _)")

        def decorator(cls: type[T]) -> type[T]:
            self.add(name, cls)
            return cls

        return decorator

    def add(self, name: str, cls: type[T]) -> None:
        if not (isinstance(cls, type) and issubclass(cls, self.base)):
            raise TypeError(
                f"{cls!r} is not a {self.base.__name__}; cannot register as {self.kind}"
            )
        existing = self._items.get(name)
        if existing is not None and _qualname(existing) != _qualname(cls):
            raise DuplicatePluginError(
                f"{self.kind} {name!r} is already registered by {_qualname(existing)}; "
                f"cannot register {_qualname(cls)}"
            )
        cast(Any, cls).name = name
        self._items[name] = cls

    def unregister(self, name: str) -> None:
        self._items.pop(name, None)

    # ---------------------------------------------------------------- discovery

    def discover(self, *, force: bool = False) -> None:
        """Import all modules in this registry's packages and load its entry points."""
        if self._discovered and not force:
            return
        self._discovered = True
        for pkg_name in self.packages:
            pkg = importlib.import_module(pkg_name)
            for mod in pkgutil.walk_packages(pkg.__path__, prefix=f"{pkg_name}."):
                leaf = mod.name.rsplit(".", 1)[-1]
                if not leaf.startswith("_"):
                    importlib.import_module(mod.name)
        for ep in entry_points(group=self.entry_point_group):
            obj = ep.load()
            if isinstance(obj, type) and ep.name not in self._items:
                self.add(ep.name, cast(type[T], obj))

    # ---------------------------------------------------------------- lookup

    def get(self, name: str) -> type[T]:
        if name not in self._items:
            self.discover()
        try:
            return self._items[name]
        except KeyError:
            known = ", ".join(sorted(self._items)) or "none"
            raise UnknownPluginError(f"Unknown {self.kind} {name!r}. Known: {known}") from None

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

    def __contains__(self, name: object) -> bool:
        self.discover()
        return name in self._items

    def __iter__(self) -> Iterator[str]:
        return iter(self.names())

    def __len__(self) -> int:
        return len(self.names())

    def __repr__(self) -> str:
        return f"Registry({self.kind!r}, {len(self._items)} registered)"


def _qualname(cls: type[Any]) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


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
fill_models: Registry[FillModel[Any]] = Registry(
    "fill_models", FillModel, ("backtestlab.engine.fills",)
)
sizers: Registry[PositionSizer[Any]] = Registry(
    "sizers", PositionSizer, ("backtestlab.engine.sizing",)
)
