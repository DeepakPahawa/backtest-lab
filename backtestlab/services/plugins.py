"""Plugin catalogue with parameter schemas, for auto-generated forms."""

from __future__ import annotations

import re
from typing import Any

from backtestlab.core import registry
from backtestlab.core.interfaces import IndicatorRequirement
from backtestlab.sdk.execution import ExecutionSpec
from backtestlab.services.common import NotFoundError, clean

ENGINE_KINDS = ("cost_models", "slippage_models", "fill_models", "sizers", "outcome_classifiers")


_HELPER_RE = re.compile(r"\b([a-z_]+)\(")
_PRICE_RE = re.compile(r"\b(open|high|low|close|volume|oi|hl2|hlc3|ohlc4)\b")


def _indicator_row(req: IndicatorRequirement, role: str) -> dict[str, Any]:
    args = ", ".join(f"{k}={v}" for k, v in req.params.items())
    return {
        "name": req.name.upper(),
        "params": {k: v for k, v in req.params.items()},
        "label": f"{req.name.upper()}({args})",
        "timeframe": req.timeframe.value if req.timeframe else None,
        "role": role,
    }


def _strategy_catalog(cls: Any, s: Any) -> dict[str, Any]:
    """What a strategy checks: the indicators it uses, the price fields and helper functions its
    rules read, and its entry / exit rules in words. Shown on the Plugins page."""
    from backtestlab.sdk.expr import FUNCTIONS

    spec = getattr(cls, "spec", None)
    texts: dict[str, str] = dict(getattr(cls, "texts", {}))
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(req: IndicatorRequirement, role: str) -> None:
        row = _indicator_row(req, role)
        if row["label"] + str(row["timeframe"]) not in seen:
            seen.add(row["label"] + str(row["timeframe"]))
            rows.append(row)

    if hasattr(s, "declared_indicators"):
        for req in s.declared_indicators():
            add(req, "signal")
    else:
        for req in s.required_indicators():
            add(req, "signal")
    exits = list(s.exits())
    for rule in exits:
        for req in rule.requirements():
            add(req, "risk")
    joined = " ".join(texts.values())
    helpers = sorted({h for h in _HELPER_RE.findall(joined) if h in FUNCTIONS})
    inputs = sorted(set(_PRICE_RE.findall(joined)))
    return {
        "title": getattr(spec, "title", "") or name_to_title(cls.name),
        "family": getattr(spec, "family", "") or "",
        "aliases": registry.strategies.aliases_of(cls.name),
        "indicators": rows,
        "inputs": inputs,
        "helpers": helpers,
        "entry_long": texts.get("entry_long", ""),
        "entry_short": texts.get("entry_short", ""),
        "exit_rule": texts.get("exit_long", "") or texts.get("exit_short", ""),
        "exits": _level_stop(texts) + [_describe_exit(r) for r in exits],
        "entry_order": _entry_order(s, texts),
    }


def _level_stop(texts: dict[str, str]) -> list[str]:
    """A ``stop_loss: {level: ...}`` stop (not an exit rule object), in words."""
    return [f"Stop-loss at {texts['stop_level']} (signal day)"] if "stop_level" in texts else []


def _entry_order(s: Any, texts: dict[str, str]) -> str:
    """How the buy is placed: next bar's open, or a limit order at a price expression."""
    if "entry_limit" not in texts:
        return "Market buy at the next bar's open"
    return (
        f"Limit buy at {texts['entry_limit']} (signal day), working "
        f"{s.limit_bars} sessions from the next bar"
    )


def name_to_title(name: str) -> str:
    return " ".join(
        w.upper() if w in ("etf", "rsi", "ema", "sma") else w.capitalize() for w in name.split("_")
    )


def _describe_exit(rule: Any) -> str:
    fields = getattr(rule, "__dataclass_fields__", {})
    args = ", ".join(
        f"{k}={getattr(rule, k)}" for k in fields if getattr(rule, k, None) not in (None, "")
    )
    return f"{type(rule).__name__}({args})"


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
        extra |= _strategy_catalog(cls, s)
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
