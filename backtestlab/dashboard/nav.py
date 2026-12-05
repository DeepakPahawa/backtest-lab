"""Page registry filled by ``app.py`` on every run, so views can switch to each other."""

from __future__ import annotations

from typing import Any

PAGES: dict[str, Any] = {}
