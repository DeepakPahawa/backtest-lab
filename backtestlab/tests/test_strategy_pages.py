"""Strategy pages keep the strategy fixed and save the last run per (page, universe)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backtestlab.services import etf_trend_plan, stock_trend_plan
from backtestlab.services import strategy_pages as sp
from backtestlab.services.common import ServiceError
from backtestlab.services.etf_trend_plan import TrendPlanRequest
from backtestlab.services.stock_trend_plan import StockTrendPlanRequest
from backtestlab.settings import get_settings


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _fake(req: Any) -> dict[str, Any]:
    return {"request": req.model_dump(mode="json"), "trades": [{"symbol": "X"}]}


def test_run_forces_the_page_strategy_and_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake(req: TrendPlanRequest) -> dict[str, Any]:
        seen.append(req.strategy)
        return _fake(req)

    monkeypatch.setattr(etf_trend_plan, "run_trend_plan", fake)
    assert sp.load("etf_trend", "etf") is None
    saved = sp.run_etf("etf_trend", TrendPlanRequest(strategy="etf_income", capital=5e5))
    assert seen == ["etf_trend"]  # the request's own strategy is ignored
    again = sp.load("etf_trend", "etf")
    assert again is not None
    assert again.result["trades"] == [{"symbol": "X"}]
    assert again.request["capital"] == 5e5
    assert again.saved_at == saved.saved_at
    assert sp.load("etf_trend", "stock") is None  # universes are saved apart
    assert sp.load("etf_income", "etf") is None  # and so are pages


def test_last_universe_follows_the_latest_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(etf_trend_plan, "run_trend_plan", _fake)
    monkeypatch.setattr(stock_trend_plan, "run_stock_trend_plan", _fake)
    assert sp.last_universe("stock_momentum") is None
    sp.run_etf("stock_momentum", TrendPlanRequest())
    assert sp.last_universe("stock_momentum") == "etf"
    sp.run_stock("stock_momentum", StockTrendPlanRequest())
    assert sp.last_universe("stock_momentum") == "stock"


def test_bad_pages_are_refused() -> None:
    with pytest.raises(ServiceError):
        sp.load("no_such_strategy", "etf")
    with pytest.raises(ServiceError):
        sp.load("../evil", "etf")


def test_unreadable_save_counts_as_never_run() -> None:
    p = sp._path("etf_trend", "etf")
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    assert sp.load("etf_trend", "etf") is None


def test_every_frontend_strategy_page_is_a_usable_strategy() -> None:
    import re as _re

    src = (Path(__file__).parents[2] / "frontend/src/shell/strategyPages.ts").read_text()
    ids = _re.findall(r"^\s+id: '([a-z0-9_]+)'", src, _re.M)
    assert ids
    for page in ids:
        sp._check(page)  # raises if unknown or without a daily buy signal


def test_presets_version_by_name_and_round_trip() -> None:
    from backtestlab.services import strategy_presets as sp2

    body = sp2.PresetCreate(name="Tight stop", request={"capital": 5e5, "stop_value": 10.0})
    assert sp2.list_presets("etf_trend", "stock") == []
    one = sp2.save_preset("etf_trend", "stock", body)
    two = sp2.save_preset("etf_trend", "stock", body.model_copy(update={"name": "tight STOP"}))
    other = sp2.save_preset("etf_trend", "stock", body.model_copy(update={"name": "Wide"}))
    assert (one.version, two.version, other.version) == (1, 2, 1)
    saved = sp2.list_presets("etf_trend", "stock")
    assert [p.id for p in saved] == [one.id, two.id, other.id]
    assert saved[0].request["capital"] == 5e5
    assert saved[0].request["strategy"] == "etf_trend"  # the page's strategy is forced
    assert sp2.list_presets("etf_trend", "etf") == []  # universes are kept apart


def test_preset_delete_and_bad_input() -> None:
    from backtestlab.services import strategy_presets as sp2

    p = sp2.save_preset("etf_trend", "etf", sp2.PresetCreate(name="a", request={}))
    sp2.delete_preset("etf_trend", "etf", p.id)
    assert sp2.list_presets("etf_trend", "etf") == []
    with pytest.raises(ServiceError):
        sp2.delete_preset("etf_trend", "etf", p.id)
    with pytest.raises(ServiceError):
        sp2.save_preset("etf_trend", "etf", sp2.PresetCreate(name="b", request={"capital": "x"}))
