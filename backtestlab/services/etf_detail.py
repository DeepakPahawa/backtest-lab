"""ETF Detail: one ETF's underlying assets, NAV and the numbers needed before placing a trade.

A read-only lookup, not a simulation: nothing here signals, fills or sizes a backtest trade.

Sources, and what each one is trusted for:

* **Profile** (symbol, name, ISIN, underlying index, class, lot, face value, listing date) comes
  from ``DATA_DIR/universes/ETF_meta.csv``, NSE's ETF list saved next to the ETF universe.
* **Market** (last close, day change, 52-week range, 20-day average volume and traded value) is
  computed from the stored daily bars only, up to and including the last stored bar. A stale last
  bar is reported as ``stale_days`` rather than hidden.
* **Live** (last price, **NAV**, premium / discount of price to NAV) is fetched on demand from
  NSE's public ETF listing and cached for ``QUOTE_TTL`` seconds. Kite carries neither NAV nor
  holdings. When NSE cannot be reached every live field is ``None`` and ``live.reason`` says why;
  the rest of the page still works. Premium = ``price / NAV - 1`` in percent; positive means the
  ETF trades above its NAV.
* **Holdings** (the underlying assets): equity index ETFs get the index constituents from NSE with
  an *approximate* weight, each stock's share of the index's total free-float market cap (the
  published index weight can differ where a cap applies). Gold and silver ETFs hold the metal,
  described without a weight feed. Debt, liquid and global-index ETFs have no machine-readable
  holdings feed: the underlying is named and the factsheet is the source. ``holdings.basis``
  states which of these applies.
* **Screener** lists every ETF of the universe with its category, 20-day average traded value and
  volume from the stored bars, and today's live volume, price and NAV premium from the one NSE
  listing. Categories are exclusive: Bank (underlying name has "bank", not "ex-bank"), Gold,
  Silver, Debt, Global, Hybrid, and Equity for every other equity-class ETF. ``in_my_list``
  marks the user's own list (``MY_ETFS``). Live fields are ``None`` for every row when NSE cannot be
  reached.
* **Ticket** sizes a hypothetical buy of ``amount`` rupees at the live price (else the last
  close), in whole units that are a multiple of the lot, and prices the round trip with the
  dated Zerodha delivery charges (no brokerage, ETF STT on the sale of equity-oriented ETFs only,
  nil for gold / silver / debt), the same rule as ``services/etf_topn``. Slippage and the bid-ask
  spread are not included. The break-even is the price rise that pays the round-trip charges.
"""

from __future__ import annotations

import contextlib
import csv
import math
import threading
import time
from collections.abc import Callable
from datetime import date
from typing import Any, Literal

import pandas as pd
import requests
from pydantic import BaseModel, Field

from backtestlab.core.timeframe import Timeframe
from backtestlab.engine.costs.zerodha import load_schedule
from backtestlab.services.common import NotFoundError, ServiceError, clean, get_ctx
from backtestlab.services.etf_topn import Charges
from backtestlab.services.etf_trend_plan import MY_ETFS
from backtestlab.services.universes import UniverseSelector, resolve_symbols

NSE_HOME = "https://www.nseindia.com"
NSE_ETF_URL = f"{NSE_HOME}/api/etf"
NSE_INDEX_URL = f"{NSE_HOME}/api/equity-stockIndices"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
QUOTE_TTL = 60.0
INDEX_TTL = 3600.0
TIMEOUT = 8.0
CHART_BARS = 252
NO_STT_CLASSES = {"COMMODITY", "DEBT"}
METALS = {"GOLD": "Physical gold bullion", "SILVER": "Physical silver bullion"}


# --------------------------------------------------------------------------- response models


class Profile(BaseModel):
    symbol: str
    name: str
    isin: str
    underlying: str
    asset_class: str
    kind: str = Field(description="GOLD, SILVER or empty.")
    listed: str | None
    lot: int | None
    face_value: float | None


class PricePoint(BaseModel):
    date: str
    close: float


class Market(BaseModel):
    available: bool
    last_date: str | None = None
    stale_days: int | None = None
    last_close: float | None = None
    prev_close: float | None = None
    change_pct: float | None = None
    high_52w: float | None = None
    low_52w: float | None = None
    range_position_pct: float | None = Field(
        default=None,
        description="Where the last close sits in the 52-week range, 0 low - 100 high.",
    )
    avg_volume_20d: float | None = None
    avg_traded_value_20d: float | None = None
    history: list[PricePoint] = Field(default_factory=list)


class Live(BaseModel):
    available: bool
    reason: str | None = None
    as_of: str | None = None
    price: float | None = None
    nav: float | None = None
    premium_pct: float | None = None
    change_pct: float | None = None
    volume: float | None = None
    source: str = "NSE"


class Holding(BaseModel):
    symbol: str
    name: str
    weight_pct: float | None = None
    price: float | None = None
    change_pct: float | None = None


class Holdings(BaseModel):
    basis: Literal["INDEX_CONSTITUENTS", "PHYSICAL_METAL", "NOT_AVAILABLE"]
    underlying: str
    note: str
    reason: str | None = None
    rows: list[Holding] = Field(default_factory=list)


class Ticket(BaseModel):
    amount: float
    price: float | None
    price_source: Literal["LIVE", "LAST_CLOSE", "NONE"]
    units: int
    value: float
    buy_charges: float
    sell_charges: float
    round_trip_pct: float | None
    breakeven_pct: float | None
    rates_effective: str | None = None


class EtfDetail(BaseModel):
    profile: Profile
    market: Market
    live: Live
    holdings: Holdings
    ticket: Ticket


# --------------------------------------------------------------------------- live feed


class FeedError(RuntimeError):
    """NSE could not be reached or answered something unusable."""


class NseFeed:
    """Public NSE endpoints, behind a cookie handshake and a small TTL cache."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, Any]] = {}
        self._session: requests.Session | None = None

    def _get(self, url: str, params: dict[str, str] | None = None) -> Any:
        try:
            if self._session is None:
                s = requests.Session()
                s.headers.update({"User-Agent": UA, "Accept": "application/json"})
                s.get(NSE_HOME, timeout=TIMEOUT)  # sets the cookies the API calls need
                self._session = s
            r = self._session.get(
                url, params=params, timeout=TIMEOUT, headers={"Referer": f"{NSE_HOME}/"}
            )
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            self._session = None
            status = getattr(getattr(exc, "response", None), "status_code", None)
            why = f"HTTP {status}" if status else type(exc).__name__
            raise FeedError(f"NSE unreachable: {why}") from exc

    def _cached(self, key: str, ttl: float, load: Callable[[], Any]) -> Any:
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
        value = load()
        with self._lock:
            self._cache[key] = (time.monotonic(), value)
        return value

    def etf_quotes(self) -> dict[str, dict[str, Any]]:
        def load() -> dict[str, dict[str, Any]]:
            body = self._get(NSE_ETF_URL)
            rows = body.get("data") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise FeedError("NSE ETF listing had an unexpected shape")
            out = {
                str(r["symbol"]).strip().upper(): {**r, "_as_of": body.get("timestamp")}
                for r in rows
                if isinstance(r, dict) and r.get("symbol")
            }
            return out

        out: dict[str, dict[str, Any]] = self._cached("etf", QUOTE_TTL, load)
        return out

    def index_rows(self, index_name: str) -> list[dict[str, Any]]:
        def load() -> list[dict[str, Any]]:
            body = self._get(NSE_INDEX_URL, {"index": index_name})
            rows = body.get("data") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise FeedError("NSE index listing had an unexpected shape")
            return [r for r in rows if isinstance(r, dict) and not r.get("priority")]

        out: list[dict[str, Any]] = self._cached(f"idx:{index_name}", INDEX_TTL, load)
        return out


_FEED = NseFeed()


# --------------------------------------------------------------------------- pieces


def _f(v: Any) -> float | None:
    """A finite float, or None."""
    try:
        x = float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _meta_row(symbol: str) -> dict[str, str] | None:
    path = get_ctx().settings.data_dir / "universes" / "ETF_meta.csv"
    if not path.exists():
        return None
    with path.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if r["Symbol"].strip().upper() == symbol:
                return {k: (v or "").strip() for k, v in r.items() if k}
    return None


def _load_bars(symbol: str) -> pd.DataFrame | None:
    ctx = get_ctx()
    info = ctx.store.series_info(f"NSE:{symbol}", Timeframe.D1.base)
    if info is None:
        return None
    bars = ctx.loader.load(info.instrument, Timeframe.D1, None, None)
    return None if bars is None or bars.empty else bars


def _profile(symbol: str, row: dict[str, str]) -> Profile:
    text = f"{symbol} {row.get('Underlying Asset', '')} {row.get('Underlying Key', '')}".upper()
    kind = "SILVER" if "SILV" in text else "GOLD" if "GOLD" in text else ""
    listed = None
    with contextlib.suppress(ValueError, TypeError):
        listed = pd.to_datetime(row.get("DateofListing", ""), format="%d-%b-%y").date().isoformat()
    lot = _f(row.get("MarketLot"))
    return Profile(
        symbol=symbol,
        name=row.get("SecurityName", "") or symbol,
        isin=row.get("ISINNumber", ""),
        underlying=row.get("Underlying Key", "") or row.get("Underlying Asset", ""),
        asset_class=row.get("ETF Underlying", "").upper(),
        kind=kind,
        listed=listed,
        lot=int(lot) if lot else None,
        face_value=_f(row.get("FaceValue")),
    )


def market_stats(bars: pd.DataFrame | None, today: date | None = None) -> Market:
    """Price and liquidity facts from the stored daily bars, none from after the last bar."""
    if bars is None or bars.empty:
        return Market(available=False)
    bars = bars.sort_index()
    close = bars["close"].astype(float)
    last_day = pd.Timestamp(bars.index[-1]).date()
    year = bars.iloc[-252:]
    last, prev = float(close.iloc[-1]), float(close.iloc[-2]) if len(close) > 1 else None
    hi, lo = float(year["high"].max()), float(year["low"].min())
    tail = bars.iloc[-20:]
    traded = (tail["close"] * tail["volume"]).astype(float)
    today = today or pd.Timestamp.now(tz="Asia/Kolkata").date()
    return Market(
        available=True,
        last_date=last_day.isoformat(),
        stale_days=(today - last_day).days,
        last_close=last,
        prev_close=prev,
        change_pct=None if not prev else (last / prev - 1) * 100,
        high_52w=hi,
        low_52w=lo,
        range_position_pct=None if hi <= lo else (last - lo) / (hi - lo) * 100,
        avg_volume_20d=float(tail["volume"].astype(float).mean()),
        avg_traded_value_20d=float(traded.mean()),
        history=[
            PricePoint(date=d.date().isoformat(), close=float(c))
            for d, c in zip(
                pd.DatetimeIndex(close.index[-CHART_BARS:]), close.iloc[-CHART_BARS:], strict=True
            )
        ],
    )


def live_quote_from(row: dict[str, Any] | None) -> Live:
    """Parse one NSE ETF listing row; ``None`` (not listed) gives an empty quote."""
    if row is None:
        return Live(available=False)
    price, nav = _f(row.get("ltP")), _f(row.get("nav"))
    return Live(
        available=True,
        as_of=None if row.get("_as_of") is None else str(row["_as_of"]),
        price=price,
        nav=nav,
        premium_pct=(price / nav - 1) * 100 if price and nav else None,
        change_pct=_f(row.get("per")),
        volume=_f(row.get("qty")),
    )


def live_quote(symbol: str, feed: NseFeed) -> Live:
    try:
        row = feed.etf_quotes().get(symbol)
    except FeedError as exc:
        return Live(available=False, reason=str(exc))
    if row is None:
        return Live(available=False, reason=f"{symbol} is not in NSE's ETF listing")
    return live_quote_from(row)


def _nse_index_name(underlying: str) -> str:
    return underlying.upper().strip()


def holdings_for(profile: Profile, feed: NseFeed) -> Holdings:
    """The underlying assets of the ETF; see the module docstring for what each basis means."""
    if profile.kind in METALS:
        return Holdings(
            basis="PHYSICAL_METAL",
            underlying=METALS[profile.kind],
            note="Holds the metal itself (with a little cash); there is no stock list to show.",
        )
    if profile.asset_class != "EQUITY":
        return Holdings(
            basis="NOT_AVAILABLE",
            underlying=profile.underlying,
            note="No machine-readable holdings feed for this class; see the fund's factsheet.",
        )
    name = _nse_index_name(profile.underlying)
    try:
        rows = feed.index_rows(name)
    except FeedError as exc:
        return Holdings(
            basis="NOT_AVAILABLE",
            underlying=profile.underlying,
            note="Constituents could not be fetched.",
            reason=str(exc),
        )
    if not rows:
        return Holdings(
            basis="NOT_AVAILABLE",
            underlying=profile.underlying,
            note="NSE lists no constituents for this index name (a BSE or MSCI index, say).",
        )
    caps = [_f(r.get("ffmc")) for r in rows]
    total = sum(c for c in caps if c)
    out = [
        Holding(
            symbol=str(r.get("symbol", "")),
            name=str((r.get("meta") or {}).get("companyName") or r.get("symbol", "")),
            weight_pct=c / total * 100 if c and total else None,
            price=_f(r.get("lastPrice")),
            change_pct=_f(r.get("pChange")),
        )
        for r, c in zip(rows, caps, strict=True)
    ]
    out.sort(key=lambda h: -(h.weight_pct or 0))
    return Holdings(
        basis="INDEX_CONSTITUENTS",
        underlying=profile.underlying,
        note="Index constituents; weight is each stock's share of free-float market cap, "
        "approximate against the published index weight.",
        rows=out,
    )


def ticket_for(
    amount: float, price: float | None, source: str, lot: int, asset_class: str
) -> Ticket:
    if not price or price <= 0:
        return Ticket(
            amount=amount, price=None, price_source="NONE", units=0, value=0.0,
            buy_charges=0.0, sell_charges=0.0, round_trip_pct=None, breakeven_pct=None,
        )  # fmt: skip
    step = max(lot, 1)
    units = int(amount // (price * step)) * step
    value = units * price
    ctx = get_ctx()
    override = ctx.settings.data_dir / "zerodha_charges.yaml"
    schedule = load_schedule(override if override.exists() else None)
    charges = Charges(schedule)
    on = pd.Timestamp.now(tz="Asia/Kolkata").date()
    equity = asset_class not in NO_STT_CLASSES
    buy = charges(value, buy=True, on=on, equity_etf=equity)
    sell = charges(value, buy=False, on=on, equity_etf=equity)
    rt = None if value <= 0 else (buy + sell) / value * 100
    return Ticket(
        amount=amount,
        price=price,
        price_source="LIVE" if source == "LIVE" else "LAST_CLOSE",
        units=units,
        value=value,
        buy_charges=buy,
        sell_charges=sell,
        round_trip_pct=rt,
        breakeven_pct=rt,
        rates_effective=schedule.version_on(on).effective.isoformat(),
    )


# --------------------------------------------------------------------------- screener


class ScreenerRow(BaseModel):
    symbol: str
    name: str
    category: str
    asset_class: str
    in_my_list: bool
    last_close: float | None = None
    avg_volume_20d: float | None = None
    avg_traded_value_20d: float | None = None
    live_volume: float | None = None
    live_price: float | None = None
    premium_pct: float | None = None


class Screener(BaseModel):
    live: Live
    categories: list[str]
    rows: list[ScreenerRow]


def category_of(profile: Profile) -> str:
    """One exclusive category per ETF (see the module docstring)."""
    if profile.kind:
        return profile.kind.capitalize()
    if profile.asset_class == "EQUITY":
        name = profile.underlying.upper().replace("EX-BANK", "")
        return "Bank" if "BANK" in name else "Equity"
    return {"DEBT": "Debt", "GLOBAL INDICES": "Global", "HYBRID": "Hybrid"}.get(
        profile.asset_class, "Other"
    )


def _volume_stats(bars: pd.DataFrame | None) -> tuple[float | None, float | None, float | None]:
    if bars is None or bars.empty:
        return None, None, None
    tail = bars.sort_index().iloc[-20:]
    vol = tail["volume"].astype(float)
    return float(tail["close"].iloc[-1]), float(vol.mean()), float((tail["close"] * vol).mean())


def get_screener(feed: NseFeed | None = None) -> Any:
    """Every ETF with category, liquidity and live volume, for sorting and filtering."""
    ctx = get_ctx()
    path = ctx.settings.data_dir / "universes" / "ETF_meta.csv"
    if not path.exists():
        raise NotFoundError("ETF_meta.csv is missing from the universes folder")
    with path.open(encoding="utf-8-sig") as fh:
        meta = {r["Symbol"].strip().upper(): {k: (v or "").strip() for k, v in r.items() if k}
                for r in csv.DictReader(fh)}  # fmt: skip
    stored = set(resolve_symbols(ctx, UniverseSelector(name="ETF")))
    feed = feed or _FEED
    try:
        quotes, live = feed.etf_quotes(), Live(available=True)
    except FeedError as exc:
        quotes, live = {}, Live(available=False, reason=str(exc))
    rows: list[ScreenerRow] = []
    for sym in sorted(stored & meta.keys()):
        prof = _profile(sym, meta[sym])
        last, avg_vol, avg_tv = _volume_stats(_load_bars(sym))
        q = live_quote_from(quotes.get(sym))
        rows.append(
            ScreenerRow(
                symbol=sym,
                name=prof.name,
                category=category_of(prof),
                asset_class=prof.asset_class,
                in_my_list=sym in MY_ETFS,
                last_close=last,
                avg_volume_20d=avg_vol,
                avg_traded_value_20d=avg_tv,
                live_volume=q.volume,
                live_price=q.price,
                premium_pct=q.premium_pct,
            )
        )
    cats = sorted({r.category for r in rows})
    return clean(Screener(live=live, categories=cats, rows=rows).model_dump())


# --------------------------------------------------------------------------- entry point


def get_etf_detail(symbol: str, amount: float = 100_000.0, feed: NseFeed | None = None) -> Any:
    sym = symbol.strip().upper()
    if not math.isfinite(amount) or amount <= 0:
        raise ServiceError("amount must be a positive number of rupees", 422)
    row = _meta_row(sym)
    if row is None:
        raise NotFoundError(f"{sym} is not in the ETF list")
    feed = feed or _FEED
    profile = _profile(sym, row)
    market = market_stats(_load_bars(sym))
    live = live_quote(sym, feed)
    price, source = (live.price, "LIVE") if live.price else (market.last_close, "LAST_CLOSE")
    detail = EtfDetail(
        profile=profile,
        market=market,
        live=live,
        holdings=holdings_for(profile, feed),
        ticket=ticket_for(amount, price, source, profile.lot or 1, profile.asset_class),
    )
    return clean(detail.model_dump())
