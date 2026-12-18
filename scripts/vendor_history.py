"""Fetch daily candles from a non-Kite source, and cross-check a stored series against one.

    uv run python scripts/vendor_history.py fetch --source yahoo --symbols RELIANCE,TCS
    uv run python scripts/vendor_history.py fetch --source nse --symbols RELIANCE --from 2017-01-01
    uv run python scripts/vendor_history.py validate --symbols RELIANCE --primary kite
    uv run backtestlab data import data_store/vendor/yahoo/NSE/RELIANCE/day.csv \
        --symbol RELIANCE -x NSE --interval day --adjustment vendor

Rules of the thing:

* Sources, in trust order after Kite: ``yahoo`` (Yahoo Finance chart API, ``SYM.NS`` /
  ``SYM.BO`` / ``^NSEI``; its ``close`` is split/bonus-adjusted, not dividend-adjusted, so it is
  imported as ``--adjustment vendor`` like Kite) and ``nse`` (NSE bhavcopy archives; raw,
  unadjusted prices of the EQ/BE/BZ series, so it is imported as ``--adjustment raw`` and
  back-adjusted with ``data adjust``). Only daily bars: no free source has trustworthy intraday
  history back to 2017.
* ``fetch`` writes ``data_store/vendor/<source>/<EXCHANGE>/<SYMBOL>/day.csv`` (columns
  ``date,open,high,low,close,volume``) for ``backtestlab data import``; it never writes the
  store itself. Default range is 2001-01-01 to today; the source decides how far back it goes.
* ``validate`` reads the stored 1D series and a reference from a *different* source
  (kite/import → yahoo, falling back to nse; yahoo → nse; nse → yahoo). It compares on common
  dates: (1) coverage — trading days in one and not the other; (2) close-to-close returns,
  which agree across adjusted and raw sources except on corporate-action days, flagged when
  they differ by more than ``--tol`` (default 1%); (3) price level over the last 20 common
  days, which must agree within ``--tol`` once both are past the latest split. The NSE
  reference is sampled (``--samples`` consecutive-day pairs spread over the range), not full.
  Reports go to ``data_store/vendor/validation/``.
* Exit codes: 0 all agree, 1 a mismatch, 3 no reference could be fetched (not proof either way).
* Network calls send a generic User-Agent, nothing that identifies the user.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests

from backtestlab.core.market import IST

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
DEFAULT_FROM = date(2001, 1, 1)
MIN_FROM = date(2017, 1, 1)
GRACE = timedelta(days=10)  # first session of 2017 counts as "from 2017"
YAHOO_INDEX = {
    "NIFTY 50": "^NSEI",
    "NIFTY BANK": "^NSEBANK",
    "NIFTY IT": "^CNXIT",
    "NIFTY NEXT 50": "^NSMIDCP",
    "INDIA VIX": "^INDIAVIX",
    "SENSEX": "^BSESN",
}
NSE_SERIES = ("EQ", "BE", "BZ")
NEW_BHAV_FROM = date(2024, 7, 8)  # NSE switched to the UDiFF bhavcopy format
COLS = ["open", "high", "low", "close", "volume"]


def _root() -> Path:
    from backtestlab.settings import get_settings

    return Path(get_settings().data_dir) / "vendor"


# --------------------------------------------------------------------------- yahoo


def yahoo_daily(symbol: str, exchange: str, start: date, end: date) -> pd.DataFrame:
    """Split-adjusted daily OHLCV from Yahoo's chart API, indexed by IST date."""
    ticker = YAHOO_INDEX.get(symbol.upper()) or f"{symbol}.{'BO' if exchange == 'BSE' else 'NS'}"
    t0 = int(datetime.combine(start, datetime.min.time(), IST).timestamp())
    t1 = int(datetime.combine(end + timedelta(days=1), datetime.min.time(), IST).timestamp())
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ticker)}"
    params: dict[str, str | int] = {"period1": t0, "period2": t1, "interval": "1d"}
    r = requests.get(url, params=params, headers=UA, timeout=30)
    r.raise_for_status()
    res = (r.json().get("chart") or {}).get("result") or []
    if not res or not res[0].get("timestamp"):
        return pd.DataFrame(columns=COLS)
    q = res[0]["indicators"]["quote"][0]
    idx = pd.to_datetime(res[0]["timestamp"], unit="s", utc=True).tz_convert(IST).normalize()
    df = pd.DataFrame({c: q.get(c) for c in COLS}, index=idx).dropna(subset=["close"])
    df = df[~df.index.duplicated(keep="last")]
    df.index = pd.Index([ts.date() for ts in df.index])
    return df.astype(float)


# --------------------------------------------------------------------------- nse bhavcopy


def _bhav_url(d: date) -> str:
    if d >= NEW_BHAV_FROM:
        return (
            "https://archives.nseindia.com/content/cm/"
            f"BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
        )
    mon = d.strftime("%b").upper()
    return (
        "https://archives.nseindia.com/content/historical/EQUITIES/"
        f"{d.year}/{mon}/cm{d:%d}{mon}{d.year}bhav.csv.zip"
    )


def bhavcopy(d: date, session: requests.Session) -> pd.DataFrame | None:
    """One day's NSE cash bhavcopy (cached), as SYMBOL-indexed raw OHLCV; None if no file."""
    cache = _root() / "nse" / "bhav" / f"{d:%Y%m%d}.csv"
    if cache.exists():
        raw = pd.read_csv(cache)
    else:
        r = session.get(_bhav_url(d), headers=UA, timeout=30)
        if r.status_code == 404 or not r.content.startswith(b"PK"):
            return None
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            raw = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])))
        cache.parent.mkdir(parents=True, exist_ok=True)
        raw.to_csv(cache, index=False)
        time.sleep(0.3)  # be polite to the archive
    raw.columns = [str(c).strip() for c in raw.columns]
    if "TckrSymb" in raw.columns:  # UDiFF
        raw = raw.rename(
            columns={
                "TckrSymb": "symbol",
                "SctySrs": "series",
                "OpnPric": "open",
                "HghPric": "high",
                "LwPric": "low",
                "ClsPric": "close",
                "TtlTradgVol": "volume",
            }
        )
    else:
        raw = raw.rename(columns={c: c.lower() for c in raw.columns}).rename(
            columns={"tottrdqty": "volume"}
        )
    raw["series"] = raw["series"].astype(str).str.strip()
    raw["symbol"] = raw["symbol"].astype(str).str.strip()
    raw = raw[raw["series"].isin(NSE_SERIES)]
    return raw.drop_duplicates("symbol").set_index("symbol")[COLS].astype(float)


def nse_daily(symbols: list[str], days: list[date]) -> dict[str, pd.DataFrame]:
    """Raw daily bars for ``symbols`` on ``days`` (weekends/holidays simply have no file)."""
    rows: dict[str, dict[date, object]] = {s: {} for s in symbols}
    with requests.Session() as session:
        for d in days:
            if d.weekday() >= 5:
                continue
            day = bhavcopy(d, session)
            if day is None:
                continue
            for s in symbols:
                if s in day.index:
                    rows[s][d] = day.loc[s]
    return {s: pd.DataFrame.from_dict(v, orient="index", columns=COLS) for s, v in rows.items()}


# --------------------------------------------------------------------------- fetch


def cmd_fetch(a: argparse.Namespace) -> int:
    symbols = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    start = date.fromisoformat(a.from_)
    end = date.fromisoformat(a.to) if a.to else datetime.now(IST).date()
    if a.source == "nse":
        if a.exchange != "NSE":
            print("nse bhavcopy covers NSE only", file=sys.stderr)
            return 2
        days = [start + timedelta(n) for n in range((end - start).days + 1)]
        frames = nse_daily(symbols, days)
    else:
        frames = {s: yahoo_daily(s, a.exchange, start, end) for s in symbols}
    worst = 0
    for s, df in frames.items():
        if df.empty:
            print(f"{s}: no data from {a.source}")
            worst = max(worst, 3)
            continue
        out = _root() / a.source / a.exchange / s.replace(" ", "_") / "day.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        df.sort_index().rename_axis("date").to_csv(out)
        first = min(df.index)
        note = "" if first <= MIN_FROM else f"  (starts after {MIN_FROM}: check listing date)"
        adj = "raw" if a.source == "nse" else "vendor"
        print(f"{s}: {len(df)} bars {first}..{max(df.index)} -> {out} [--adjustment {adj}]{note}")
    return worst


# --------------------------------------------------------------------------- validate


@dataclass
class Report:
    symbol: str
    primary: str
    reference: str
    stored_range: str
    history_start: str = "-"
    common_days: int = 0
    missing_in_store: int = 0
    missing_in_reference: int = 0
    return_mismatches: int = 0
    level_diff_pct: float | None = None
    ok: bool = True
    notes: list[str] = field(default_factory=list)


def _stored(symbol: str, exchange: str) -> tuple[pd.DataFrame, str]:
    from backtestlab.cli.data_cmds import _ctx
    from backtestlab.core.timeframe import Timeframe

    key = f"{exchange}:{symbol}"
    ctx = _ctx()
    for info in ctx.store.list_series():
        if info.key == key and info.timeframe is Timeframe.D1:
            df = ctx.store.read(info.instrument, Timeframe.D1)
            df.index = pd.Index([ts.date() for ts in df.index])
            return df[COLS].astype(float), info.source
    return pd.DataFrame(columns=COLS), ""


def compare(
    stored: pd.DataFrame,
    ref: pd.DataFrame,
    rep: Report,
    *,
    tol: float,
    sampled: bool,
    same_adjustment: bool = True,
) -> Report:
    from backtestlab.cli.data_cmds import _ctx

    # Yahoo carries flat rows on NSE holidays: drop them (the calendar covers 2020 onward only).
    cal = _ctx().calendar
    ref = ref[[not cal.covers(d) or cal.is_trading_day(d) for d in ref.index]]
    common = stored.index.intersection(ref.index)
    rep.common_days = len(common)
    if len(common) < 2:
        rep.ok = False
        rep.notes.append("fewer than 2 common days")
        return rep
    if not sampled:
        lo, hi = max(min(stored.index), min(ref.index)), min(max(stored.index), max(ref.index))
        s_days = {d for d in stored.index if lo <= d <= hi}
        r_days = {d for d in ref.index if lo <= d <= hi}
        rep.missing_in_store = len(r_days - s_days)
        rep.missing_in_reference = len(s_days - r_days)
        if rep.missing_in_store:
            miss = ", ".join(str(d) for d in sorted(r_days - s_days)[:5])
            rep.notes.append(f"missing in store e.g. {miss}")
    a, b = stored.loc[common, "close"], ref.loc[common, "close"]
    # Returns only between days that are consecutive in the stored series.
    pos = pd.Series(range(len(stored)), index=stored.index).loc[common]
    pairs = pos.diff() == 1
    ra, rb = a.pct_change()[pairs], b.pct_change()[pairs]
    bad = (ra - rb).abs() > tol
    rep.return_mismatches = int(bad.sum())
    if rep.return_mismatches:
        trip = zip(ra.index[bad], ra[bad], rb[bad], strict=True)
        sample = [f"{d}: {x:+.2%} vs {y:+.2%}" for d, x, y in trip]
        by_year = pd.Series(1, index=[d.year for d in ra.index[bad]]).groupby(level=0).sum()
        years = ", ".join(f"{y}:{n}" for y, n in by_year.items())
        rep.notes.append(f"return mismatches by year {years}")
        rep.notes.append("first (one-off = split/bonus day): " + "; ".join(sample[:5]))
    tail = common[-20:]
    level_ok = True
    if same_adjustment:
        rep.level_diff_pct = float(np.median(np.abs(a.loc[tail] / b.loc[tail] - 1)) * 100)
        level_ok = rep.level_diff_pct <= tol * 100
    else:
        rep.notes.append("price level not compared: adjusted vs raw (returns still are)")
    allowed = max(2, int(0.005 * int(pairs.sum())))
    rep.ok = (
        rep.return_mismatches <= allowed
        and level_ok
        and rep.missing_in_store <= max(3, int(0.01 * len(common)))
    )
    return rep


def validate_one(symbol: str, a: argparse.Namespace) -> Report:
    stored, source = _stored(symbol, a.exchange)
    primary = a.primary or source or "kite"
    if stored.empty:
        return Report(symbol, primary, "-", "-", ok=False, notes=["no stored 1D series"])
    first = str(min(stored.index))
    if a.from_:
        stored = stored[stored.index >= date.fromisoformat(a.from_)]
    rng = f"{min(stored.index)}..{max(stored.index)}"
    order = {"yahoo": ["nse"], "nse": ["yahoo"]}.get(primary, ["yahoo", "nse"])
    if a.exchange != "NSE":
        order = [r for r in order if r != "nse"]
    for ref_name in order:
        try:
            if ref_name == "yahoo":
                ref = yahoo_daily(symbol, a.exchange, min(stored.index), max(stored.index))
                sampled = False
            else:
                days = list(stored.index)
                picks = np.linspace(1, len(days) - 1, num=min(a.samples, len(days) - 1)).astype(int)
                want = sorted({days[i] for p in picks for i in (p - 1, p)})
                ref = nse_daily([symbol], want)[symbol]
                sampled = True
        except (requests.RequestException, ValueError, KeyError, zipfile.BadZipFile) as e:
            print(f"{symbol}: {ref_name} unavailable ({type(e).__name__})", file=sys.stderr)
            continue
        if ref.empty:
            continue
        rep = Report(symbol, primary, ref_name + (" (sampled)" if sampled else ""), rng, first)
        raw = {"nse": True, "yahoo": False}
        same = raw[ref_name] == (primary == "nse" or (primary == "import" and a.raw))
        return compare(stored, ref, rep, tol=a.tol, sampled=sampled, same_adjustment=same)
    return Report(symbol, primary, "none", rng, first, ok=False, notes=["no reference reachable"])


def cmd_validate(a: argparse.Namespace) -> int:
    symbols = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    reports = [validate_one(s, a) for s in symbols]
    outdir = _root() / "validation"
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(IST).strftime("%Y%m%dT%H%M%S")
    (outdir / f"{stamp}.json").write_text(json.dumps([asdict(r) for r in reports], indent=2))
    code = 0
    for r in reports:
        if r.reference == "none":
            status, code = "NO-REFERENCE", max(code, 3)
        elif r.ok:
            status = "OK"
        else:
            status, code = "MISMATCH", 1
        lvl = "-" if r.level_diff_pct is None else f"{r.level_diff_pct:.2f}%"
        print(
            f"{status} {a.exchange}:{r.symbol} {r.primary} vs {r.reference} [{r.stored_range}] "
            f"common={r.common_days} missing_in_store={r.missing_in_store} "
            f"missing_in_ref={r.missing_in_reference} ret_mismatch={r.return_mismatches} "
            f"level_diff={lvl}"
        )
        for n in r.notes:
            print(f"    {n}")
        if r.history_start != "-" and date.fromisoformat(r.history_start) > MIN_FROM + GRACE:
            print(f"    history starts {r.history_start}, after {MIN_FROM}: backfill or confirm")
    return 0 if code == 3 and not a.strict else code


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="Download daily bars to data_store/vendor/<source>/")
    f.add_argument("--source", choices=["yahoo", "nse"], required=True)
    v = sub.add_parser("validate", help="Cross-check stored 1D series against another source")
    v.add_argument("--primary", choices=["kite", "yahoo", "nse", "import"], default=None)
    v.add_argument("--tol", type=float, default=0.01, help="Return/level tolerance (0.01 = 1%%)")
    v.add_argument("--samples", type=int, default=8, help="Day pairs to sample from NSE")
    v.add_argument("--raw", action="store_true", help="--primary import series is unadjusted")
    v.add_argument("--strict", action="store_true", help="Exit 3 when no reference is reachable")
    for p in (f, v):
        p.add_argument("--symbols", required=True, help="Comma-separated trading symbols")
        p.add_argument("--exchange", "-x", default="NSE", choices=["NSE", "BSE"])
        p.add_argument("--from", dest="from_", default=None if p is v else str(DEFAULT_FROM))
        p.add_argument("--to", default=None)
    a = ap.parse_args()
    sys.exit(cmd_fetch(a) if a.cmd == "fetch" else cmd_validate(a))


if __name__ == "__main__":
    main()
