"""``backtestlab alerts telegram-test`` and ``nudge``: Telegram is faked at the HTTP layer, so
nothing leaves the machine, and the bot token must never show in any output."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import requests
from pydantic import SecretStr
from typer.testing import CliRunner

from backtestlab.cli import alert_cmds
from backtestlab.cli.alert_cmds import alerts_app
from backtestlab.services import data as data_svc
from backtestlab.settings import LiveSettings, Settings

TOKEN = "123456:SECRET-TOKEN"


def fake_telegram(
    monkeypatch: pytest.MonkeyPatch,
    *,
    configured: bool = True,
    status: int = 200,
    public_url: str = "http://127.0.0.1:8000",
) -> list[Any]:
    """Settings with (or without) a bot, and ``requests.post`` recording what would be sent."""
    live = LiveSettings(
        telegram_bot_token=SecretStr(TOKEN) if configured else None,
        telegram_chat_id="42" if configured else None,
        public_url=public_url,
    )
    settings = Settings(_env_file=None, live=live)
    monkeypatch.setattr(alert_cmds, "get_settings", lambda: settings)
    posted: list[Any] = []

    def post(url: str, json: Any = None, timeout: float = 0) -> Any:
        posted.append((url, json))
        return SimpleNamespace(status_code=status)

    monkeypatch.setattr(requests, "post", post)
    return posted


def test_telegram_test_reports_success(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = fake_telegram(monkeypatch)
    res = CliRunner().invoke(alerts_app, ["telegram-test"])
    assert res.exit_code == 0
    assert "Sent to chat 42" in res.output
    assert TOKEN not in res.output
    assert posted[0][1]["chat_id"] == "42"


def test_telegram_test_explains_a_rejected_token(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_telegram(monkeypatch, status=401)
    res = CliRunner().invoke(alerts_app, ["telegram-test"])
    assert res.exit_code != 0
    assert "HTTP 401" in res.output
    assert TOKEN not in res.output


@pytest.mark.parametrize("cmd", ["telegram-test", "nudge"])
def test_commands_need_telegram_configured(monkeypatch: pytest.MonkeyPatch, cmd: str) -> None:
    posted = fake_telegram(monkeypatch, configured=False)
    res = CliRunner().invoke(alerts_app, [cmd])
    assert res.exit_code != 0
    assert "LIVE__TELEGRAM_BOT_TOKEN" in res.output
    assert posted == []


def test_nudge_sends_the_link_even_when_logged_in_and_warns_about_a_local_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = fake_telegram(monkeypatch)
    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": True})
    res = CliRunner().invoke(alerts_app, ["nudge"])
    assert res.exit_code == 0
    assert "will not open from your phone" in res.output
    text = posted[0][1]["text"]
    assert text.startswith("[test] ")
    assert text.endswith("http://127.0.0.1:8000/kite/login")


def test_nudge_with_a_reachable_url_does_not_warn(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = fake_telegram(monkeypatch, public_url="https://mini.tailnet.ts.net")
    monkeypatch.setattr(data_svc, "kite_status", lambda **kw: {"logged_in": False})
    res = CliRunner().invoke(alerts_app, ["nudge"])
    assert res.exit_code == 0
    assert "phone" not in res.output
    assert posted[0][1]["text"].endswith("https://mini.tailnet.ts.net/kite/login")
