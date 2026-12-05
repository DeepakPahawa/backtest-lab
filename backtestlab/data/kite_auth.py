"""Kite Connect login flow and the cached daily access token.

Flow: open :meth:`KiteAuth.login_url` in a browser, sign in on Zerodha's site, and Kite
redirects to your app's redirect URL with a ``request_token``. That token arrives either via the
tiny local callback server (:func:`wait_for_callback`, ``/kite/callback``) or pasted at a CLI
prompt (:func:`parse_request_token`). :meth:`KiteAuth.complete_login` exchanges it for an
access token with ``generate_session`` and caches it with its login time.

Kite access tokens expire every day at about 06:00 IST. A cached token past that point, or a
``TokenException`` from any API call, raises :class:`TokenExpiredError`, which tells the user to
run ``backtestlab kite login`` again.

Tokens are never logged: the cache file is written with mode 0600, reprs hide the token, and
``backtestlab.log`` caps kiteconnect's own (token-leaking) DEBUG logger at WARNING.
"""

from __future__ import annotations

import html
import json
import os
import secrets
import threading
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlencode, urlparse

from backtestlab.core.market import IST
from backtestlab.data.timeutil import now_ist
from backtestlab.log import get_logger

if TYPE_CHECKING:
    from kiteconnect import KiteConnect

    from backtestlab.settings import Settings

log = get_logger(__name__)

TOKEN_EXPIRY_TIME = time(6, 0)
"""Kite access tokens are invalidated daily at about 06:00 IST."""

LOGIN_HINT = "Run `backtestlab kite login` to start a new session."

KiteFactory = Callable[..., "KiteConnect"]


class KiteAuthError(RuntimeError):
    pass


class TokenExpiredError(KiteAuthError):
    """No valid Kite session: never logged in, the daily token expired, or Kite rejected it."""

    def __init__(self, reason: str = "Kite session expired") -> None:
        super().__init__(f"{reason}. {LOGIN_HINT}")


def token_expiry(login_at: datetime) -> datetime:
    """The next 06:00 IST strictly after ``login_at``."""
    local = login_at.astimezone(IST)
    cutoff = datetime.combine(local.date(), TOKEN_EXPIRY_TIME, tzinfo=IST)
    return cutoff if local < cutoff else cutoff + timedelta(days=1)


@dataclass(frozen=True)
class KiteSession:
    access_token: str = field(repr=False)
    user_id: str
    login_at: datetime

    @property
    def expires_at(self) -> datetime:
        return token_expiry(self.login_at)

    def is_expired(self, now: datetime | None = None) -> bool:
        return (now or now_ist()) >= self.expires_at

    def to_json(self) -> dict[str, str]:
        return {
            "access_token": self.access_token,
            "user_id": self.user_id,
            "login_at": self.login_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> KiteSession:
        return cls(
            access_token=str(data["access_token"]),
            user_id=str(data.get("user_id", "")),
            login_at=datetime.fromisoformat(str(data["login_at"])),
        )


class SessionCache:
    """The cached session file (JSON, mode 0600). With ``key`` (a Fernet key, from
    ``SESSION_ENCRYPTION_KEY``) the file is encrypted at rest; a plain file left from before
    the key was set is still read once, and re-written encrypted on the next login."""

    def __init__(self, path: Path, key: str | None = None) -> None:
        self.path = path
        self._fernet: Any = None
        if key:
            from cryptography.fernet import Fernet

            try:
                self._fernet = Fernet(key.encode())
            except ValueError as exc:
                raise KiteAuthError(
                    "SESSION_ENCRYPTION_KEY is not a valid Fernet key "
                    "(generate one with `backtestlab live gen-key`)"
                ) from exc

    def __repr__(self) -> str:
        return f"SessionCache({str(self.path)!r}, encrypted={self._fernet is not None})"

    def _decode(self, raw: bytes) -> dict[str, Any]:
        if self._fernet is not None and not raw.lstrip().startswith(b"{"):
            from cryptography.fernet import InvalidToken

            try:
                raw = self._fernet.decrypt(raw)
            except InvalidToken:
                raise ValueError("cannot decrypt the session file (wrong key?)") from None
        data: dict[str, Any] = json.loads(raw)
        return data

    def load(self) -> KiteSession | None:
        try:
            return KiteSession.from_json(self._decode(self.path.read_bytes()))
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError):
            log.warning("kite_session_cache_unreadable", path=str(self.path))
            return None

    def save(self, session: KiteSession) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = json.dumps(session.to_json()).encode()
        if self._fernet is not None:
            payload = self._fernet.encrypt(payload)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def _default_factory(**kwargs: Any) -> KiteConnect:
    from kiteconnect import KiteConnect

    return KiteConnect(**kwargs)


class KiteAuth:
    def __init__(
        self,
        api_key: str,
        api_secret: str | None,
        cache: SessionCache,
        *,
        access_token_override: str | None = None,
        kite_factory: KiteFactory | None = None,
        clock: Callable[[], datetime] = now_ist,
    ) -> None:
        self._api_key = api_key
        self._api_secret = api_secret
        self.cache = cache
        self._override = access_token_override or None
        self._factory = kite_factory or _default_factory
        self._clock = clock

    def __repr__(self) -> str:
        return f"KiteAuth(cache={str(self.cache.path)!r})"

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> KiteAuth:
        key = settings.kite_api_key.get_secret_value() if settings.kite_api_key else ""
        if not key:
            raise KiteAuthError("Set KITE_API_KEY in .env or the environment (see .env.example)")
        secret = settings.kite_api_secret.get_secret_value() if settings.kite_api_secret else None
        override = (
            settings.kite_access_token.get_secret_value() if settings.kite_access_token else None
        )
        return cls(
            key,
            secret,
            SessionCache(
                settings.kite_session_file,
                settings.session_encryption_key.get_secret_value()
                if settings.session_encryption_key
                else None,
            ),
            access_token_override=override,
            **kwargs,
        )

    # ---------------------------------------------------------------- login

    def login_url(self, state: str | None = None) -> str:
        """Kite's login page. ``state`` is echoed back on the redirect (CSRF check)."""
        url = self._factory(api_key=self._api_key).login_url()
        if state:
            url += "&" + urlencode({"redirect_params": urlencode({"state": state})})
        return str(url)

    def complete_login(self, request_token: str) -> KiteSession:
        """Exchange a ``request_token`` for an access token and cache it."""
        if not self._api_secret:
            raise KiteAuthError("Set KITE_API_SECRET in .env or the environment to log in")
        from kiteconnect import exceptions as kex

        kite = self._factory(api_key=self._api_key)
        try:
            data = kite.generate_session(request_token, api_secret=self._api_secret)
        except kex.TokenException as exc:
            raise KiteAuthError(
                "Kite rejected the request token (they are single-use and expire within "
                "minutes). Log in again."
            ) from exc
        session = KiteSession(
            access_token=str(data["access_token"]),
            user_id=str(data.get("user_id", "")),
            login_at=self._clock(),
        )
        self.cache.save(session)
        log.info("kite_login_ok", user_id=session.user_id, expires_at=str(session.expires_at))
        return session

    def logout(self) -> None:
        self.cache.clear()

    # ---------------------------------------------------------------- session

    def session(self) -> KiteSession:
        """The current valid session; raises :class:`TokenExpiredError` otherwise."""
        cached = self.cache.load()
        if cached is None:
            raise TokenExpiredError("Not logged in to Kite")
        if cached.is_expired(self._clock()):
            raise TokenExpiredError(
                f"Kite session from {cached.login_at:%Y-%m-%d %H:%M} IST expired at "
                f"{cached.expires_at:%Y-%m-%d %H:%M} IST"
            )
        return cached

    def access_token(self) -> str:
        if self._override:
            return self._override
        return self.session().access_token

    def client(self) -> KiteConnect:
        """An authenticated ``KiteConnect`` client."""
        return self._factory(api_key=self._api_key, access_token=self.access_token())


# --------------------------------------------------------------------------- request token


def new_state() -> str:
    return secrets.token_urlsafe(16)


def parse_request_token(
    text: str, expected_state: str | None = None, *, require_state: bool = False
) -> str:
    """A request token from a raw token or the full redirect URL pasted by the user.
    ``require_state``: a redirect without ``state`` is refused too (browser callbacks)."""
    text = text.strip()
    if not text:
        raise KiteAuthError("No request token given")
    if "://" not in text and "request_token=" not in text:
        return text
    query = parse_qs(urlparse(text).query if "://" in text else text.lstrip("?"))
    params = {k: v[0] for k, v in query.items() if v}
    return _token_from_params(params, expected_state, require_state=require_state)


def _token_from_params(
    params: dict[str, str], expected_state: str | None, *, require_state: bool = False
) -> str:
    status = params.get("status")
    if status and status != "success":
        raise KiteAuthError(f"Kite login did not succeed (status={status})")
    if expected_state is not None:
        given = params.get("state")
        if (given is None and require_state) or (given is not None and given != expected_state):
            raise KiteAuthError("Login callback state mismatch; ignoring it")
    token = params.get("request_token")
    if not token:
        raise KiteAuthError("Redirect URL has no request_token")
    return token


def wait_for_callback(host: str, port: int, *, state: str | None, timeout: float = 300.0) -> str:
    """Serve ``GET /kite/callback`` on ``host:port`` until Kite redirects there; return the
    request token. The server shuts down as soon as one valid callback arrives."""
    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from starlette.requests import Request

    done = threading.Event()
    result: dict[str, str | Exception] = {}
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    async def callback(request: Request) -> HTMLResponse:
        try:
            result["token"] = _token_from_params(dict(request.query_params), state)
        except KiteAuthError as exc:
            result["error"] = exc
            done.set()
            return HTMLResponse(
                f"<h3>BacktestLab: login failed</h3><p>{html.escape(str(exc))}</p>", 400
            )
        done.set()
        return HTMLResponse(
            "<h3>BacktestLab: Kite login received.</h3><p>You can close this tab.</p>"
        )

    # A plain route: the handler gets the raw request, no parameter injection.
    app.add_route("/kite/callback", callback, methods=["GET"])

    config = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = _time.monotonic() + 10
    while not server.started and thread.is_alive() and _time.monotonic() < deadline:
        _time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        raise KiteAuthError(
            f"Could not listen on {host}:{port} (port in use?). Set KITE_CALLBACK_PORT or use "
            "`backtestlab kite login --no-callback`."
        )
    try:
        if not done.wait(timeout):
            raise KiteAuthError(f"No Kite callback on http://{host}:{port}/kite/callback")
    finally:
        server.should_exit = True
        thread.join(timeout=5)
    err = result.get("error")
    if isinstance(err, Exception):
        raise err
    return str(result["token"])
