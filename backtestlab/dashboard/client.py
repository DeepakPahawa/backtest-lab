"""A small HTTP client for the Backtest Lab API (used by the dashboard, and handy in scripts)."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

import requests

DEFAULT_URL = "http://127.0.0.1:8000"
FINAL = ("DONE", "FAILED", "INTERRUPTED")


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ApiClient:
    def __init__(
        self, base_url: str | None = None, timeout: float = 120.0, token: str | None = None
    ) -> None:
        self.base_url = (base_url or os.environ.get("BACKTESTLAB_API_URL") or DEFAULT_URL).rstrip(
            "/"
        )
        self.timeout = timeout
        self._http = requests.Session()
        token = token or os.environ.get("BACKTESTLAB_API_TOKEN") or os.environ.get("API_TOKEN")
        if token:
            self._http.headers["Authorization"] = f"Bearer {token}"

    def __repr__(self) -> str:
        return f"ApiClient({self.base_url!r})"

    def request(self, method: str, path: str, *, json: Any = None, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None}
        try:
            resp = self._http.request(
                method, f"{self.base_url}{path}", json=json, params=clean, timeout=self.timeout
            )
        except requests.ConnectionError as exc:
            raise ApiError(
                f"Cannot reach the API at {self.base_url}. Start it with `backtestlab api serve`."
            ) from exc
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except ValueError:
                detail = resp.text
            if isinstance(detail, list):  # FastAPI request validation
                detail = "; ".join(
                    f"{'.'.join(str(p) for p in d.get('loc', [])[1:])}: {d.get('msg')}"
                    for d in detail
                )
            raise ApiError(str(detail), resp.status_code)
        return resp.json() if resp.content else None

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, **params)

    def post(self, path: str, json: Any = None, **params: Any) -> Any:
        return self.request("POST", path, json=json, **params)

    def put(self, path: str, json: Any = None, **params: Any) -> Any:
        return self.request("PUT", path, json=json, **params)

    def delete(self, path: str) -> Any:
        return self.request("DELETE", path)

    def wait(
        self,
        job: dict[str, Any],
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        *,
        poll: float = 0.7,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Poll a job until it finishes; ``FAILED`` / ``INTERRUPTED`` raise :class:`ApiError`."""
        end = None if timeout is None else time.time() + timeout
        state = job
        while state["status"] not in FINAL:
            if on_progress:
                on_progress(state)
            if end is not None and time.time() > end:
                raise ApiError(f"Job {job['id']} is still {state['status']} after {timeout}s")
            time.sleep(poll)
            state = self.get(f"/jobs/{job['id']}")
        if on_progress:
            on_progress(state)
        if state["status"] != "DONE":
            raise ApiError(state.get("error") or f"Job {state['status']}")
        return state
