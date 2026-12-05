"""Live trading over HTTP (paper mode, no Kite), API token auth and the live-mode guard."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backtestlab.api.auth import InsecureConfigError, check_config
from backtestlab.settings import LiveSettings, Settings, get_settings
from backtestlab.tests.api.conftest import Api

TOKEN = "t" * 32


def test_live_status_and_controls_in_paper_mode(api: Api) -> None:
    c = api.client
    st = c.get("/live/status").json()
    assert (st["mode"], st["enabled"], st["armed"], st["kill_switch"]) == (
        "paper",
        False,
        False,
        False,
    )
    assert st["watchlist"] == ["NIFTYBEES", "BANKBEES", "GOLDBEES"]
    assert st["paper_cash"] == 100_000
    assert st["kite"]["logged_in"] is False

    assert c.post("/live/kill", json={"on": True, "reason": "test"}).json()["kill_switch"]
    assert not c.post("/live/kill", json={"on": False}).json()["kill_switch"]

    assert c.post("/live/arm", json={"on": True}).status_code == 400  # no confirm
    assert c.post("/live/arm", json={"on": True, "confirm": "LIVE"}).status_code == 409  # disabled

    r = c.put("/live/watchlist", json={"symbols": ["tcs", "INFY"]})
    assert r.json()["watchlist"] == ["TCS", "INFY"]
    bad = c.put("/live/watchlist", json={"symbols": ["NOTLISTED"]})
    assert bad.status_code == 422
    assert "instrument master" in bad.json()["detail"]
    assert c.put("/live/watchlist", json={"symbols": ["bad symbol!"]}).status_code == 422

    assert c.post("/live/run", json={"dry_run": True}).status_code == 409  # no Kite session
    for path in ("/live/orders", "/live/positions", "/live/signals"):
        assert c.get(path).json() == []
    events = [a["event"] for a in c.get("/live/audit").json()]
    assert {"kill_switch", "watchlist"} <= set(events)


@pytest.fixture
def secured(api: Api, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("API_TOKEN", TOKEN)
    get_settings.cache_clear()
    from backtestlab.api.app import create_app

    with TestClient(create_app()) as client:
        yield client
    get_settings.cache_clear()


def test_api_token_required_except_public_paths(secured: TestClient) -> None:
    assert secured.get("/live/status").status_code == 401
    assert secured.get("/plugins", headers={"Authorization": "Bearer nope"}).status_code == 401
    ok = secured.get("/live/status", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200
    assert secured.get("/health").status_code == 200
    # the callback is public (it only finishes Zerodha's login) and still validates its input
    assert secured.get("/kite/callback").status_code == 400


def test_live_mode_refuses_to_run_without_api_token(tmp_path: Path) -> None:
    live = LiveSettings(enabled=True, mode="live")
    with pytest.raises(InsecureConfigError, match="API_TOKEN"):
        check_config(Settings(_env_file=None, live=live))
    with pytest.raises(InsecureConfigError, match="24 characters"):
        check_config(Settings(_env_file=None, live=live, api_token="short"))
    check_config(Settings(_env_file=None, live=live, api_token=TOKEN))
