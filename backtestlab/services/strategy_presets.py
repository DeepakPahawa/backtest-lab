"""Saved presets of a strategy page: named, versioned snapshots of every setting.

Rules of a preset:

* **A preset is the exact request** a page sends (strategy parameters, period, entry filters, exits,
  stop / target, fund rules, instruments, capital), so applying it and pressing Run gives the same
  numbers again on the same data.
* **Per ``(page, universe)``**, one file ``<page>__<universe>__presets.json`` next to the saved
  runs in ``DATA_DIR/strategy_pages/``.
* **Versions**: saving under a name that already exists never overwrites; it adds the next version
  (``v2``, ``v3`` ...) of that name. Old versions stay until deleted.
* The request is validated against the universe's request model before it is stored, and the page's
  own strategy is forced (a page owns its strategy).
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backtestlab.data.timeutil import now_ist
from backtestlab.services import etf_trend_plan as etf
from backtestlab.services import stock_trend_plan as stock
from backtestlab.services.common import ServiceError
from backtestlab.services.strategy_pages import Universe, _check, _path


class Preset(BaseModel):
    id: str
    name: str
    version: int
    created_at: str
    request: dict[str, Any]


class PresetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    request: dict[str, Any]


def _file(page: str, universe: Universe) -> Path:
    base = _path(page, universe)  # validates the page name
    return base.with_name(f"{page}__{universe}__presets.json")


def list_presets(page: str, universe: Universe) -> list[Preset]:
    _check(page)
    try:
        raw = _file(page, universe).read_text(encoding="utf-8")
        return [Preset.model_validate(p) for p in json.loads(raw)]
    except (FileNotFoundError, ValueError, TypeError):
        return []


def _write(page: str, universe: Universe, items: list[Preset]) -> None:
    path = _file(page, universe)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("[" + ",".join(p.model_dump_json() for p in items) + "]")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save_preset(page: str, universe: Universe, body: PresetCreate) -> Preset:
    _check(page)
    name = body.name.strip()
    if not name:
        raise ServiceError("A preset needs a name.", 422)
    model = etf.TrendPlanRequest if universe == "etf" else stock.StockTrendPlanRequest
    try:
        req = model.model_validate({**body.request, "strategy": page})
    except ValueError as exc:
        raise ServiceError(f"Settings are not valid: {exc}", 422) from exc
    items = list_presets(page, universe)
    same = [p.version for p in items if p.name.casefold() == name.casefold()]
    preset = Preset(
        id=uuid.uuid4().hex[:8],
        name=name,
        version=max(same, default=0) + 1,
        created_at=now_ist().isoformat(timespec="seconds"),
        request=req.model_dump(mode="json"),
    )
    _write(page, universe, [*items, preset])
    return preset


def delete_preset(page: str, universe: Universe, preset_id: str) -> None:
    items = list_presets(page, universe)
    kept = [p for p in items if p.id != preset_id]
    if len(kept) == len(items):
        raise ServiceError(f"No saved preset {preset_id!r}.", 404)
    _write(page, universe, kept)
