"""Strategy pages: one app page per strategy, remembering its last run.

Rules of a strategy page:

* **The page owns the strategy.** ``page`` is a saved daily rule strategy name (the same list the
  trend-plan dropdown offers); a run always uses it, whatever the request's ``strategy`` says.
  Parameters, period, entry filters, fund rules and instruments stay the user's choices.
* **Two universes**: ``etf`` (the ETF Trend Plan simulator) and ``stock`` (the NIFTY 500 one).
* **Last run is saved**, one file per ``(page, universe)`` in ``DATA_DIR/strategy_pages/``: the
  exact request, the full result (summary, income, equity, every trade) and when it was saved.
  Opening the page shows it at once; pressing Run recalculates and replaces it. The saved result is
  a snapshot of the data at ``saved_at``, so it is shown with that time, never as fresh.
* Same simulators as the trend-plan pages, so every number and no-lookahead rule carries over.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from backtestlab.data.timeutil import now_ist
from backtestlab.services import etf_trend_plan as etf
from backtestlab.services import stock_trend_plan as stock
from backtestlab.services.common import ServiceError
from backtestlab.services.trend_options import build_strategy
from backtestlab.settings import get_settings

Universe = Literal["etf", "stock"]
_SAFE = re.compile(r"^[a-z0-9_]+$")


class SavedRun(BaseModel):
    """What a page saved: the request that was run, its result and when."""

    page: str
    universe: Universe
    saved_at: str
    request: dict[str, Any]
    result: dict[str, Any]


def _path(page: str, universe: Universe) -> Path:
    if not _SAFE.match(page):  # the name becomes a file name
        raise ServiceError(f"Bad strategy page name: {page!r}", 422)
    return get_settings().data_dir / "strategy_pages" / f"{page}__{universe}.json"


def _check(page: str) -> None:
    build_strategy(page, {})  # 404 unknown, 422 if it gives no daily buy signal


def load(page: str, universe: Universe) -> SavedRun | None:
    """The last saved run of the page, or None (never run, or the file is unreadable)."""
    _check(page)
    try:
        return SavedRun.model_validate_json(_path(page, universe).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def _save(saved: SavedRun) -> None:
    """Atomic write, so a crash never leaves half a file."""
    path = _path(saved.page, saved.universe)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(saved.model_dump_json())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def run_etf(page: str, req: etf.TrendPlanRequest) -> SavedRun:
    _check(page)
    result = etf.run_trend_plan(req.model_copy(update={"strategy": page}))
    saved = SavedRun(
        page=page,
        universe="etf",
        saved_at=now_ist().isoformat(timespec="seconds"),
        request=result["request"],
        result=result,
    )
    _save(saved)
    return saved


def run_stock(page: str, req: stock.StockTrendPlanRequest) -> SavedRun:
    _check(page)
    result = stock.run_stock_trend_plan(req.model_copy(update={"strategy": page}))
    saved = SavedRun(
        page=page,
        universe="stock",
        saved_at=now_ist().isoformat(timespec="seconds"),
        request=result["request"],
        result=result,
    )
    _save(saved)
    return saved


def last_universe(page: str) -> Universe | None:
    """The universe saved most recently on this page, so it opens where the user left off."""
    _check(page)
    best: tuple[float, Universe] | None = None
    for universe in ("etf", "stock"):
        p = _path(page, universe)
        if p.exists() and (best is None or p.stat().st_mtime > best[0]):
            best = (p.stat().st_mtime, universe)
    return best[1] if best else None
