"""NSE trading calendar from a holidays config file."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import yaml

BUNDLED_HOLIDAYS = Path(__file__).parent / "config" / "nse_holidays.yaml"


class TradingCalendar:
    def __init__(self, holidays: Iterable[date], special_sessions: Iterable[date] = ()) -> None:
        self.holidays = frozenset(holidays)
        self.special_sessions = frozenset(special_sessions)
        years = {d.year for d in self.holidays}
        self.covered_years = frozenset(years)

    def is_trading_day(self, d: date) -> bool:
        if d in self.special_sessions:
            return True
        return d.weekday() < 5 and d not in self.holidays

    def sessions(self, start: date, end: date) -> list[date]:
        """Regular trading days in ``[start, end]`` (special sessions excluded: they are
        allowed, not expected)."""
        out, d = [], start
        while d <= end:
            if d.weekday() < 5 and d not in self.holidays:
                out.append(d)
            d += timedelta(days=1)
        return out

    def covers(self, d: date) -> bool:
        """Whether the holiday list includes ``d``'s year (otherwise checks are unreliable)."""
        return d.year in self.covered_years

    def is_special(self, d: date) -> bool:
        """A special session (Muhurat etc.): open on a weekend/holiday, maybe at odd hours."""
        return d in self.special_sessions

    def fingerprint(self) -> str:
        """Stable hash of the holiday and special-session lists (for cache invalidation)."""
        text = ",".join(sorted(d.isoformat() for d in self.holidays))
        text += "|" + ",".join(sorted(d.isoformat() for d in self.special_sessions))
        return hashlib.sha256(text.encode()).hexdigest()[:16]


def load_calendar(path: str | Path | None = None) -> TradingCalendar:
    return _load(str(Path(path) if path else BUNDLED_HOLIDAYS))


@lru_cache(maxsize=4)
def _load(path: str) -> TradingCalendar:
    data = yaml.safe_load(Path(path).read_text()) or {}
    holidays: list[date] = []
    for days in (data.get("holidays") or {}).values():
        holidays.extend(_as_date(d) for d in days or [])
    special = [_as_date(d) for d in data.get("special_sessions") or []]
    return TradingCalendar(holidays, special)


def _as_date(value: object) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))
