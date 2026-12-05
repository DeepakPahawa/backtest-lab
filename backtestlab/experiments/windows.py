"""Time windows: the in-sample / out-of-sample split, walk-forward windows, and slicing bars to a
window without leaking the future.

Every window is ``[start, end)`` in IST. A run over a window gets bars that CLOSED before
``end`` (``bar_end <= end``, on every timeframe, so a weekly bar still forming is absent) and
begins trading at ``start``; bars before ``start`` are kept as indicator warm-up.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime

import pandas as pd

from backtestlab.core.market import IST
from backtestlab.core.timeframe import Timeframe
from backtestlab.experiments.spec import ExperimentSpec


@dataclass(frozen=True, slots=True)
class Window:
    start: pd.Timestamp
    end: pd.Timestamp
    """Exclusive."""

    @property
    def start_dt(self) -> datetime:
        return self.start.to_pydatetime()

    def label(self) -> str:
        return f"{self.start:%Y-%m-%d}..{(self.end - pd.Timedelta(days=1)):%Y-%m-%d}"

    def to_json(self) -> list[str]:
        return [self.start.date().isoformat(), self.end.date().isoformat()]


def ist_midnight(day: date) -> pd.Timestamp:
    return pd.Timestamp(day).tz_localize(IST)


def period(spec: ExperimentSpec) -> Window:
    """The whole experiment period; ``end`` is inclusive in the spec, exclusive here."""
    return Window(ist_midnight(spec.start), ist_midnight(spec.end) + pd.Timedelta(days=1))


def split_windows(spec: ExperimentSpec) -> tuple[Window, Window]:
    """(in-sample, out-of-sample): ``split.oos_start`` or the last ``oos_fraction`` of the days."""
    whole = period(spec)
    if spec.split.oos_start is not None:
        cut = ist_midnight(spec.split.oos_start)
    else:
        span = whole.end - whole.start
        cut = (whole.start + span * (1.0 - spec.split.oos_fraction)).normalize()
    return Window(whole.start, cut), Window(cut, whole.end)


def walk_forward_windows(spec: ExperimentSpec) -> list[tuple[Window, Window]]:
    """Rolling (or anchored) ``(in-sample, out-of-sample)`` pairs, stepping by the OOS length.

    The last OOS window may be cut short by the period's end if at least half of it fits.
    """
    wf = spec.walk_forward
    whole = period(spec)
    is_off = pd.DateOffset(months=wf.in_sample_months)
    oos_off = pd.DateOffset(months=wf.out_of_sample_months)
    out: list[tuple[Window, Window]] = []
    k = 0
    while True:
        is_start = whole.start if wf.anchored else whole.start + oos_off * k
        is_end = whole.start + is_off + oos_off * k
        oos_end = is_end + oos_off
        if is_end >= whole.end:
            break
        if oos_end > whole.end:
            if (whole.end - is_end) * 2 < (oos_end - is_end):
                break
            oos_end = whole.end
        out.append((Window(is_start, is_end), Window(is_end, oos_end)))
        k += 1
    return out


def slice_frames(
    frames: Mapping[Timeframe, pd.DataFrame], end: pd.Timestamp
) -> dict[Timeframe, pd.DataFrame]:
    """Bars that closed on or before ``end`` (falls back to the bar start for frames without
    ``bar_end``). Cached indicator fingerprints stay valid: the slice is a prefix."""
    out: dict[Timeframe, pd.DataFrame] = {}
    for tf, frame in frames.items():
        if "bar_end" in frame.columns:
            keep = pd.DatetimeIndex(frame["bar_end"]) <= end
        else:
            keep = frame.index < end
        sliced = frame[keep]
        sliced.attrs = dict(frame.attrs)
        out[tf] = sliced
    return out
