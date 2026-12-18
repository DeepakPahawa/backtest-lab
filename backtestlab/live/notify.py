"""Notifications (login reminders, signals, fills, GTTs, errors). A failing notifier only logs:
it must never stop an order from being tracked."""

from __future__ import annotations

from typing import Any, Protocol

from backtestlab.log import get_logger

log = get_logger(__name__)


class Notifier(Protocol):
    def send(self, text: str) -> bool | None:
        """``False`` when delivery failed; ``None``/``True`` otherwise."""
        ...


class LogNotifier:
    def send(self, text: str) -> None:
        log.info("live_notice", text=text)


class MemoryNotifier:
    """Collects messages (tests, dry runs)."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


class TelegramNotifier:
    API = "https://api.telegram.org"

    def __init__(self, token: str, chat_id: str, *, timeout: float = 10.0) -> None:
        self._token = token
        self.chat_id = chat_id
        self.timeout = timeout
        self.last_error: str | None = None
        """Why the last send failed: an HTTP status or an exception type, never the token."""

    def __repr__(self) -> str:
        return f"TelegramNotifier(chat_id={self.chat_id!r})"

    def send(self, text: str) -> bool:
        import requests

        log.info("live_notice", text=text)
        try:
            resp = requests.post(
                f"{self.API}/bot{self._token}/sendMessage",
                json={"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True},
                timeout=self.timeout,
            )
            if resp.status_code >= 400:
                log.warning("telegram_failed", status=resp.status_code)
                self.last_error = f"HTTP {resp.status_code}"
                return False
        except Exception as exc:  # the URL holds the token: never log the exception text
            log.warning("telegram_failed", error=type(exc).__name__)
            self.last_error = type(exc).__name__
            return False
        self.last_error = None
        return True


def build_notifier(settings: Any) -> Notifier:
    live = settings.live
    if live.telegram_bot_token and live.telegram_chat_id:
        return TelegramNotifier(live.telegram_bot_token.get_secret_value(), live.telegram_chat_id)
    return LogNotifier()
