"""Timeframes and how each maps to Kite's native intervals.

Backtest timeframes are 1H, 4H, 1D, 1W and 1M; the minute timeframes are for internal use.

Kite serves minute, 3/5/10/15/30/60-minute and day candles, so 1H and 1D are fetched directly.
4H is built from 60-minute bars, and 1W / 1M from daily bars, by the resampler in
``backtestlab.data``.
"""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum


class Timeframe(StrEnum):
    M1 = "1min"
    M3 = "3min"
    M5 = "5min"
    M10 = "10min"
    M15 = "15min"
    M30 = "30min"
    H1 = "1H"
    H4 = "4H"
    D1 = "1D"
    W1 = "1W"
    MN1 = "1M"

    @classmethod
    def parse(cls, text: str) -> Timeframe:
        """Parse a timeframe from its value or a common alias (case-sensitive for ``1M``)."""
        key = text.strip()
        for tf in cls:
            if key in (tf.value, tf.name):
                return tf
        alias = _ALIASES.get(key) or _ALIASES.get(key.lower())
        if alias is None:
            valid = ", ".join(tf.value for tf in cls)
            raise ValueError(f"Unknown timeframe {text!r}. Valid: {valid}")
        return alias

    @property
    def is_intraday(self) -> bool:
        return self in _INTRADAY_MINUTES

    @property
    def minutes(self) -> int:
        """Bar length in minutes for intraday timeframes."""
        try:
            return _INTRADAY_MINUTES[self]
        except KeyError:
            raise ValueError(f"{self.value} is not an intraday timeframe") from None

    @property
    def duration(self) -> timedelta:
        """Nominal bar length for intraday timeframes (the session's last bar may be shorter)."""
        return timedelta(minutes=self.minutes)

    @property
    def kite_interval(self) -> str | None:
        """Kite's interval name, or ``None`` when the timeframe must be resampled."""
        return _KITE_INTERVALS.get(self)

    @property
    def is_native(self) -> bool:
        return self.kite_interval is not None

    @property
    def base(self) -> Timeframe:
        """The native timeframe this one is fetched as (itself when native)."""
        return _RESAMPLE_BASE.get(self, self)

    @property
    def rank(self) -> int:
        """Ordering from shortest to longest, for comparing timeframes."""
        return _ORDER.index(self)

    def is_higher_than(self, other: Timeframe) -> bool:
        return self.rank > other.rank


_ORDER: list[Timeframe] = list(Timeframe)

_INTRADAY_MINUTES: dict[Timeframe, int] = {
    Timeframe.M1: 1,
    Timeframe.M3: 3,
    Timeframe.M5: 5,
    Timeframe.M10: 10,
    Timeframe.M15: 15,
    Timeframe.M30: 30,
    Timeframe.H1: 60,
    Timeframe.H4: 240,
}

_KITE_INTERVALS: dict[Timeframe, str] = {
    Timeframe.M1: "minute",
    Timeframe.M3: "3minute",
    Timeframe.M5: "5minute",
    Timeframe.M10: "10minute",
    Timeframe.M15: "15minute",
    Timeframe.M30: "30minute",
    Timeframe.H1: "60minute",
    Timeframe.D1: "day",
}

_RESAMPLE_BASE: dict[Timeframe, Timeframe] = {
    Timeframe.H4: Timeframe.H1,
    Timeframe.W1: Timeframe.D1,
    Timeframe.MN1: Timeframe.D1,
}

_ALIASES: dict[str, Timeframe] = {
    # Kite interval names ("60minute", "day", ...) parse too.
    **{interval: tf for tf, interval in _KITE_INTERVALS.items()},
    "1m": Timeframe.M1,
    "minute": Timeframe.M1,
    "3m": Timeframe.M3,
    "5m": Timeframe.M5,
    "10m": Timeframe.M10,
    "15m": Timeframe.M15,
    "30m": Timeframe.M30,
    "1h": Timeframe.H1,
    "60min": Timeframe.H1,
    "4h": Timeframe.H4,
    "1d": Timeframe.D1,
    "d": Timeframe.D1,
    "day": Timeframe.D1,
    "1w": Timeframe.W1,
    "w": Timeframe.W1,
    "week": Timeframe.W1,
    "1mo": Timeframe.MN1,
    "month": Timeframe.MN1,
}
