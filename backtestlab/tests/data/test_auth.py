from __future__ import annotations

import json
import logging
import stat
from datetime import datetime
from pathlib import Path

import pytest

from backtestlab.core.market import IST
from backtestlab.data.kite_auth import (
    KiteAuth,
    KiteAuthError,
    KiteSession,
    SessionCache,
    TokenExpiredError,
    parse_request_token,
    token_expiry,
)
from backtestlab.log import configure_logging, get_logger
from backtestlab.tests.data.fakes import FakeKite


def ist(y: int, m: int, d: int, hh: int = 0, mm: int = 0, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=IST)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def cache(tmp_path: Path) -> SessionCache:
    return SessionCache(tmp_path / ".kite_session.json")


def make_auth(cache: SessionCache, clock: Clock, **kw: object) -> KiteAuth:
    return KiteAuth("key", "secret", cache, kite_factory=FakeKite, clock=clock, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("login", "expires"),
    [
        (ist(2024, 11, 20, 9, 30), ist(2024, 11, 21, 6, 0)),
        (ist(2024, 11, 20, 23, 59), ist(2024, 11, 21, 6, 0)),
        (ist(2024, 11, 21, 5, 59), ist(2024, 11, 21, 6, 0)),
        (ist(2024, 11, 21, 6, 0), ist(2024, 11, 22, 6, 0)),
        (datetime(2024, 11, 20, 20, 0, tzinfo=IST).astimezone(IST), ist(2024, 11, 21, 6, 0)),
    ],
)
def test_token_expiry(login: datetime, expires: datetime) -> None:
    assert token_expiry(login) == expires


def test_login_caches_session_privately(cache: SessionCache) -> None:
    clock = Clock(ist(2024, 11, 20, 9, 0))
    auth = make_auth(cache, clock)
    session = auth.complete_login("req123")
    assert session.user_id == "AB1234"
    mode = stat.S_IMODE(cache.path.stat().st_mode)
    assert mode == 0o600
    assert json.loads(cache.path.read_text())["access_token"] == "at-req123"
    assert "at-req123" not in repr(session)
    assert "secret" not in repr(auth)
    client = auth.client()
    assert isinstance(client, FakeKite)
    assert client.access_token == "at-req123"


def test_expired_session_detected(cache: SessionCache) -> None:
    clock = Clock(ist(2024, 11, 20, 9, 0))
    auth = make_auth(cache, clock)
    auth.complete_login("req123")
    clock.now = ist(2024, 11, 21, 5, 59)
    assert auth.access_token() == "at-req123"
    clock.now = ist(2024, 11, 21, 6, 0)
    with pytest.raises(TokenExpiredError, match="backtestlab kite login"):
        auth.client()


def test_not_logged_in(cache: SessionCache) -> None:
    with pytest.raises(TokenExpiredError, match="Not logged in"):
        make_auth(cache, Clock(ist(2024, 1, 1))).client()


def test_override_token_skips_cache(cache: SessionCache) -> None:
    auth = make_auth(cache, Clock(ist(2024, 1, 1)), access_token_override="env-token")
    assert auth.access_token() == "env-token"


def test_rejected_request_token(cache: SessionCache) -> None:
    with pytest.raises(KiteAuthError, match="request token"):
        make_auth(cache, Clock(ist(2024, 1, 1))).complete_login("bad")
    assert not cache.path.exists()


def test_corrupt_cache_is_ignored(cache: SessionCache) -> None:
    cache.path.write_text("{not json")
    assert cache.load() is None


def test_login_url_carries_state(cache: SessionCache) -> None:
    url = make_auth(cache, Clock(ist(2024, 1, 1))).login_url("abc")
    assert url.startswith("https://kite.zerodha.com/connect/login?api_key=key&v=3")
    assert "redirect_params=state%3Dabc" in url


@pytest.mark.parametrize(
    "text",
    [
        "tok123",
        "  tok123\n",
        "http://127.0.0.1:5000/kite/callback?action=login&type=login&status=success&request_token=tok123",
        "https://example.com/cb?request_token=tok123&state=s1&status=success",
    ],
)
def test_parse_request_token(text: str) -> None:
    assert parse_request_token(text, expected_state="s1") == "tok123"


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("", "No request token"),
        ("http://x/cb?status=error&request_token=t", "did not succeed"),
        ("http://x/cb?request_token=t&state=other", "state mismatch"),
        ("http://x/cb?status=success", "no request_token"),
    ],
)
def test_parse_request_token_errors(text: str, match: str) -> None:
    with pytest.raises(KiteAuthError, match=match):
        parse_request_token(text, expected_state="s1")


def test_session_json_roundtrip() -> None:
    s = KiteSession("tok", "U1", ist(2024, 1, 1, 10))
    assert KiteSession.from_json(s.to_json()) == s


def test_tokens_redacted_in_logs(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("DEBUG", "json")
    try:
        get_logger("t").info(
            "evt", access_token="SECRET1", api_secret="SECRET2", instrument_token=738561
        )
        logging.getLogger("kiteconnect.connect").debug("Response: 200 b'{access_token: SECRET3}'")
        err = capsys.readouterr().err
        assert "SECRET1" not in err
        assert "SECRET2" not in err
        assert "SECRET3" not in err  # kiteconnect's debug logger is capped at WARNING
        assert "738561" in err
    finally:
        configure_logging("INFO", "console")


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_callback_server_receives_token() -> None:
    import threading
    import time

    import requests

    from backtestlab.data.kite_auth import wait_for_callback

    port = _free_port()
    result: dict[str, object] = {}

    def serve() -> None:
        try:
            result["token"] = wait_for_callback("127.0.0.1", port, state="s1", timeout=10)
        except Exception as exc:
            result["error"] = exc

    t = threading.Thread(target=serve)
    t.start()
    url = f"http://127.0.0.1:{port}/kite/callback"
    for _ in range(50):
        try:
            r = requests.get(
                url, params={"status": "success", "request_token": "tok9", "state": "s1"}, timeout=2
            )
            break
        except requests.ConnectionError:
            time.sleep(0.1)
    t.join(10)
    assert r.status_code == 200
    assert "login received" in r.text
    assert result == {"token": "tok9"}
