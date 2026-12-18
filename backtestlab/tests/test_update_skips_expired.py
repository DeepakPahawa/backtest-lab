"""The daily update tops up live series only: Kite serves no candles for expired contracts."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.store import SeriesInfo
from backtestlab.data.timeutil import now_ist
from backtestlab.services import data as svc


def _series(inst: Instrument) -> SeriesInfo:
    last = now_ist() - timedelta(days=10)
    return SeriesInfo(
        key=inst.key,
        timeframe=Timeframe.D1,
        instrument=inst,
        source="kite",
        continuous=False,
        adjustment="none",
        applied_actions=(),
        requested_from=None,
        first_ts=last - timedelta(days=30),
        last_ts=last,
        rows=20,
    )


def test_update_skips_expired_contracts_even_if_last_bar_is_before_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    today = now_ist().date()
    etf = Instrument(
        instrument_token=1, tradingsymbol="NIFTYBEES", exchange=Exchange.NSE, segment=Segment.EQUITY
    )

    def option(token: int, symbol: str, expiry: date) -> Instrument:
        return Instrument(
            instrument_token=token,
            tradingsymbol=symbol,
            exchange=Exchange.NFO,
            segment=Segment.OPTIONS,
            expiry=expiry,
            strike=25000,
            option_type="CE",
            underlying="NIFTY",
        )

    expired = option(2, "NIFTYEXPIRED", today - timedelta(days=3))
    live = option(3, "NIFTYLIVE", today + timedelta(days=3))
    all_series = [_series(i) for i in (etf, expired, live)]
    store = SimpleNamespace(list_series=lambda source=None: all_series)
    seen: list[str] = []

    def fake_build_tasks(_store: Any, insts: list[Instrument], *a: Any, **k: Any) -> list[str]:
        seen.extend(i.tradingsymbol for i in insts)
        return [i.tradingsymbol for i in insts]

    monkeypatch.setattr(svc, "build_tasks", fake_build_tasks)
    req = svc.FetchRequest(update=True, timeframes=[])
    tasks, _ = svc._tasks_for_update(SimpleNamespace(store=store), req)
    assert seen == ["NIFTYBEES", "NIFTYLIVE"]
    assert len(tasks) == 2
