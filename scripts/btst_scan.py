"""BTST scanner: lists stocks on the latest bar matching strategies A/B/C.

Universe proxy: top N of NIFTY500 by trailing 1y median traded value.
Usage: .venv/bin/python scripts/btst_scan.py [TOP_N=100]
Entry: buy near close. Exit: sell at next open.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd

N = int(sys.argv[1]) if len(sys.argv) > 1 else 100
D = os.path.join(os.path.dirname(__file__), "..", "data_store")
lines = Path(f"{D}/universes/NIFTY500.txt").read_text().splitlines()
uni = [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]
rows = []
for s in uni:
    f = f"{D}/candles/NSE/EQUITY/{s}/1D.parquet"
    if not os.path.exists(f):
        continue
    d = pd.read_parquet(f, columns=["timestamp", "high", "close", "volume"])
    d = d.sort_values("timestamp")
    if len(d) < 260:
        continue
    c, h, v = d.close, d.high, d.volume
    rows.append(
        {
            "sym": s,
            "date": d.timestamp.iloc[-1].date(),
            "close": c.iloc[-1],
            "ret": c.iloc[-1] / c.iloc[-2] - 1,
            "vr": v.iloc[-1] / v.iloc[-21:-1].mean(),
            "hh20": h.iloc[-21:-1].max(),
            "hh52": h.iloc[-251:-1].max(),
            "sma200": c.iloc[-200:].mean(),
            "tov": (c * v).iloc[-250:].median(),
        }
    )
P = pd.DataFrame(rows)
last = P.date.max()
P = P[P.date == last]
P["rk"] = P.tov.rank(ascending=False)
P = P[P.rk <= N]
P["A"] = (P.close > P.hh20) & (P.ret > 0.03) & (P.close > P.sma200)
P["B"] = (P.vr > 2) & (P.ret > 0.03) & (P.close > P.sma200)
P["C"] = (P.close >= P.hh52 * 0.98) & (P.ret > 0.03) & (P.vr > 1.5)
P["hits"] = P[["A", "B", "C"]].sum(axis=1)
out = P[P.hits > 0].sort_values(["hits", "ret"], ascending=False)
print(f"BTST scan for {last}, universe = top {N} by turnover ({len(P)} stocks)")
cols = ["sym", "close", "ret", "vr", "A", "B", "C", "hits"]
print(out[cols].round(3).to_string(index=False) if len(out) else "No signals.")
