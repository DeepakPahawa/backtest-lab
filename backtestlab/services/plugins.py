"""Plugin catalogue with parameter schemas, for auto-generated forms."""

from __future__ import annotations

from typing import Any

from backtestlab.core import registry
from backtestlab.sdk.execution import ExecutionSpec
from backtestlab.services.common import NotFoundError, clean

ENGINE_KINDS = ("cost_models", "slippage_models", "fill_models", "sizers", "outcome_classifiers")


def _strategy_extras(name: str) -> dict[str, Any]:
    cls = registry.strategies.get(name)
    extra: dict[str, Any] = {
        "origin": "yaml" if getattr(cls, "kind", "") == "rules" else "python",
        "search_space": {},
        "timeframe": None,
        "confirm_timeframes": [],
        "execution": None,
    }
    try:
        extra["search_space"] = {
            n: {
                "values": [str(v) if not isinstance(v, int | float) else v for v in d.values()]
                if d.choices or d.step
                else [],
                "low": d.low,
                "high": d.high,
                "step": d.step,
            }
            for n, d in cls.params_model.search_space().items()
        }
        s = cls()
        tf = s.primary_timeframe()
        extra["timeframe"] = tf.value if tf else None
        extra["confirm_timeframes"] = [t.value for t in s.required_timeframes()]
        extra["execution"] = ExecutionSpec.parse(s.default_execution).describe()
    except Exception as exc:  # a broken strategy must not hide the others
        extra["error"] = str(exc)
    return extra


def _info(kind: str, name: str) -> dict[str, Any]:
    info = registry.get_registry(kind).describe(name).to_dict()
    if kind == "strategies":
        info |= _strategy_extras(name)
    if kind == "patterns":
        cls = registry.patterns.get(name)
        info |= {"pattern_kind": cls.kind, "emits": list(cls.patterns)}
    return info


def list_plugins(kind: str | None = None) -> dict[str, list[dict[str, Any]]]:
    kinds = (kind,) if kind else ("strategies", "indicators", "patterns", *ENGINE_KINDS)
    out: dict[str, list[dict[str, Any]]] = {}
    for k in kinds:
        try:
            reg = registry.get_registry(k)
        except registry.UnknownPluginError as exc:
            raise NotFoundError(str(exc)) from exc
        out[k] = [_info(k, n) for n in reg.names()]
    return clean(out)


def get_plugin(kind: str, name: str) -> dict[str, Any]:
    try:
        return clean(_info(registry.get_registry(kind).kind, name))
    except registry.RegistryError as exc:
        raise NotFoundError(str(exc)) from exc
