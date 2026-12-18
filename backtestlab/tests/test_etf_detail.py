"""ETF Detail: market stats from stored bars, holdings per ETF class, ticket sizing, validation."""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backtestlab.services import etf_detail as svc
from backtestlab.services.common import NotFoundError, ServiceError


def _bars(n: int = 30) -> pd.DataFrame:
    idx = pd.bdate_range("2024-01-01", periods=n, tz="Asia/Kolkata")
    c = np.arange(100.0, 100.0 + n)
    return pd.DataFrame(
        {"open": c, "high": c + 2, "low": c - 2, "close": c, "volume": np.full(n, 10.0)}, index=idx
    )


class FakeFeed(svc.NseFeed):
    def __init__(self, quotes: Any = None, rows: Any = None, fail: bool = False) -> None:
        super().__init__()
        self.quotes, self.rows, self.fail = quotes or {}, rows or [], fail

    def etf_quotes(self) -> dict[str, dict[str, Any]]:
        if self.fail:
            raise svc.FeedError("NSE unreachable: Timeout")
        return self.quotes

    def index_rows(self, index_name: str) -> list[dict[str, Any]]:
        if self.fail:
            raise svc.FeedError("NSE unreachable: Timeout")
        return self.rows


def test_market_stats_hand_computed() -> None:
    m = svc.market_stats(_bars(), today=date(2024, 2, 20))
    assert m.last_close == 129.0
    assert m.prev_close == 128.0
    assert m.high_52w == 131.0
    assert m.low_52w == 98.0
    assert m.range_position_pct == pytest.approx((129 - 98) / (131 - 98) * 100)
    assert m.avg_volume_20d == 10.0
    assert m.avg_traded_value_20d == pytest.approx(np.mean(np.arange(110.0, 130.0)) * 10)
    assert m.last_date == "2024-02-09"
    assert m.stale_days == 11


def test_market_stats_ignore_bars_after_the_cut() -> None:
    full = _bars()
    cut = svc.market_stats(full.iloc[:20], today=date(2024, 2, 20))
    assert cut.last_close == 119.0
    assert cut.high_52w == 121.0  # no value from the dropped bars


def test_no_bars_is_unavailable_not_an_error() -> None:
    assert svc.market_stats(None).available is False


def test_live_quote_premium_and_unreachable() -> None:
    feed = FakeFeed(quotes={"X": {"ltP": "101.0", "nav": "100.0", "per": "1.5", "qty": "5"}})
    live = svc.live_quote("X", feed)
    assert live.price == 101.0
    assert live.nav == 100.0
    assert live.premium_pct == pytest.approx(1.0)
    down = svc.live_quote("X", FakeFeed(fail=True))
    assert down.available is False
    assert down.nav is None
    assert "unreachable" in (down.reason or "")
    assert svc.live_quote("Y", feed).available is False


def _profile(cls: str, underlying: str, kind: str = "") -> svc.Profile:
    return svc.Profile(
        symbol="X", name="X", isin="", underlying=underlying, asset_class=cls, kind=kind,
        listed=None, lot=1, face_value=None,
    )  # fmt: skip


def test_equity_holdings_weight_by_free_float_cap() -> None:
    rows = [
        {"symbol": "A", "ffmc": 300, "lastPrice": 10, "pChange": 1},
        {"symbol": "B", "ffmc": 100, "lastPrice": 20, "pChange": -1},
    ]
    h = svc.holdings_for(_profile("EQUITY", "Nifty 50"), FakeFeed(rows=rows))
    assert h.basis == "INDEX_CONSTITUENTS"
    assert [(r.symbol, r.weight_pct) for r in h.rows] == [("A", 75.0), ("B", 25.0)]


def test_metal_debt_and_failed_holdings() -> None:
    assert svc.holdings_for(_profile("COMMODITY", "GOLD", "GOLD"), FakeFeed()).basis == (
        "PHYSICAL_METAL"
    )
    assert svc.holdings_for(_profile("DEBT", "Bond"), FakeFeed()).basis == "NOT_AVAILABLE"
    bad = svc.holdings_for(_profile("EQUITY", "Nifty 50"), FakeFeed(fail=True))
    assert bad.basis == "NOT_AVAILABLE"
    assert bad.reason


def test_ticket_whole_lots_and_charges(monkeypatch: pytest.MonkeyPatch) -> None:
    t = svc.ticket_for(1050.0, 100.0, "LIVE", 2, "EQUITY")
    assert t.units == 10
    assert t.value == 1000.0
    assert t.sell_charges > 0
    assert t.buy_charges > 0
    gold = svc.ticket_for(1050.0, 100.0, "LIVE", 2, "COMMODITY")
    assert gold.sell_charges < t.sell_charges  # no STT on the sale of a gold ETF
    none = svc.ticket_for(1000.0, None, "LIVE", 1, "EQUITY")
    assert none.units == 0
    assert none.price_source == "NONE"


def test_detail_validation_and_unknown_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ServiceError):
        svc.get_etf_detail("X", amount=-1)
    monkeypatch.setattr(svc, "_meta_row", lambda s: None)
    with pytest.raises(NotFoundError):
        svc.get_etf_detail("NOPE")


def test_detail_end_to_end_with_fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    row = {
        "Symbol": "X", "SecurityName": "X ETF", "ISINNumber": "INF1", "MarketLot": "1",
        "DateofListing": "08-Jan-02", "FaceValue": "1", "ETF Underlying": "EQUITY",
        "Underlying Key": "Nifty 50", "Underlying Asset": "Nifty 50",
    }  # fmt: skip
    monkeypatch.setattr(svc, "_meta_row", lambda s: row)
    monkeypatch.setattr(svc, "_load_bars", lambda s: _bars())
    feed = FakeFeed(quotes={"X": {"ltP": 130, "nav": 129}}, rows=[{"symbol": "A", "ffmc": 1}])
    out = svc.get_etf_detail("x", 1300.0, feed)
    assert out["profile"]["listed"] == "2002-01-08"
    assert out["ticket"]["price_source"] == "LIVE"
    assert out["ticket"]["units"] == 10
    assert out["holdings"]["rows"][0]["weight_pct"] == 100.0


def test_category_is_exclusive() -> None:
    assert svc.category_of(_profile("EQUITY", "Nifty Bank")) == "Bank"
    assert svc.category_of(_profile("EQUITY", "Nifty 50")) == "Equity"
    assert svc.category_of(_profile("EQUITY", "Nifty Financial Services Ex-Bank")) == "Equity"
    assert svc.category_of(_profile("COMMODITY", "GOLD", "GOLD")) == "Gold"
    assert svc.category_of(_profile("COMMODITY", "SILVER", "SILVER")) == "Silver"
    assert svc.category_of(_profile("DEBT", "Bond")) == "Debt"


def test_screener_rows_merge_stored_and_live(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    meta = tmp_path / "universes"
    meta.mkdir()
    (meta / "ETF_meta.csv").write_text(
        "Symbol,Underlying Asset,SecurityName,DateofListing,MarketLot,ISINNumber,FaceValue,"
        "ETF Underlying,Underlying Key\n"
        "BANKX,Nifty Bank,B,08-Jan-02,1,I1,1,EQUITY,Nifty Bank\n"
        "GOLDX,Gold,G,08-Jan-02,1,I2,1,COMMODITY,GOLD\n"
    )

    class Ctx:
        settings = type("S", (), {"data_dir": tmp_path})()

    monkeypatch.setattr(svc, "get_ctx", Ctx)
    monkeypatch.setattr(svc, "resolve_symbols", lambda c, u: ["BANKX", "GOLDX"])
    monkeypatch.setattr(svc, "_load_bars", lambda s: _bars() if s == "BANKX" else None)
    feed = FakeFeed(quotes={"BANKX": {"ltP": 10, "nav": 10, "qty": 7}})
    out = svc.get_screener(feed)
    by = {r["symbol"]: r for r in out["rows"]}
    assert by["BANKX"]["category"] == "Bank"
    assert by["BANKX"]["live_volume"] == 7.0
    assert by["BANKX"]["avg_volume_20d"] == 10.0
    assert by["GOLDX"]["avg_volume_20d"] is None
    assert by["GOLDX"]["live_volume"] is None
    assert out["categories"] == ["Bank", "Gold"]
    down = svc.get_screener(FakeFeed(fail=True))
    assert down["live"]["available"] is False
