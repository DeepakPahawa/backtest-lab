"""Results page: KPIs, equity + drawdown, trades with SUCCESS / FAILURE colouring, and a
candlestick chart with indicators, entry / exit markers and detected patterns."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from backtestlab.dashboard.charts import FAILURE, NEUTRAL, SUCCESS, candle_fig, equity_fig
from backtestlab.dashboard.client import ApiClient, ApiError
from backtestlab.dashboard.state import count, fmt, get_api, inr


def _started(r: dict[str, Any]) -> str:
    t = pd.Timestamp(r["started_at"])
    t = t.tz_localize("UTC") if t.tzinfo is None else t
    return t.tz_convert("Asia/Kolkata").strftime("%Y-%m-%d %H:%M")


def _label(r: dict[str, Any]) -> str:
    uni = (r.get("universe") or {}).get(
        "name"
    ) or f"{len((r.get('universe') or {}).get('symbols', []))} symbols"
    return f"{_started(r)} · {r['strategy']} · {r['timeframe']} · {uni} · {r['trades']} trades"


def render() -> None:
    api = get_api()
    st.title("Results")
    runs = [r for r in api.get("/backtests", status="COMPLETED", limit=200)]
    if not runs:
        st.info("No completed runs yet. Run one on the **Backtest** page.")
        return
    ids = [r["id"] for r in runs]
    want = st.session_state.get("results.run_id")
    index = ids.index(want) if want in ids else 0
    pick = st.selectbox("Run", runs, index=index, format_func=_label)
    rid = pick["id"]
    st.session_state["results.run_id"] = rid

    run = api.get(f"/backtests/{rid}")
    o = run["overall"]
    _kpis(o)
    for note in (run.get("notes") or [])[:3]:
        st.caption(f"Note: {note}")
    tabs = st.tabs(["Equity", "Trades", "Chart", "Breakdown"])
    with tabs[0]:
        eq = api.get(f"/backtests/{rid}/equity")["points"]
        st.plotly_chart(equity_fig(eq, run["initial_capital"]), use_container_width=True)
    trades = pd.DataFrame(api.get(f"/backtests/{rid}/trades"))
    with tabs[1]:
        _trades_table(trades)
    with tabs[2]:
        _chart(api, rid, trades)
    with tabs[3]:
        _breakdown(api, rid)


def _kpis(o: dict[str, Any]) -> None:
    sr = o.get("success_rate")
    lo, hi = o.get("success_rate_low"), o.get("success_rate_high")
    pf = o.get("profit_factor")
    no_losses = pf is None and (o.get("trades") or 0) > 0
    cols = st.columns(6)
    cols[0].metric(
        "Success rate",
        fmt(sr, 1, "%"),
        help=f"Wilson 95% interval {fmt(lo, 1)} to {fmt(hi, 1)}%. {o.get('confidence', '')}",
    )
    cols[1].metric("Profit factor", "no losses" if no_losses else fmt(pf))
    cols[2].metric("Expectancy / trade", inr(o.get("expectancy")))
    cols[3].metric("Max drawdown", fmt(o.get("max_drawdown_pct"), 1, "%"))
    cols[4].metric("CAGR", fmt(o.get("cagr_pct"), 1, "%"))
    cols[5].metric("Trades", count(o.get("trades")))
    cols = st.columns(6)
    cols[0].metric("Net P&L", inr(o.get("net_pnl")))
    cols[1].metric("Total return", fmt(o.get("total_return_pct"), 1, "%"))
    cols[2].metric("Avg win", inr(o.get("avg_win")))
    cols[3].metric("Avg loss", inr(o.get("avg_loss")))
    cols[4].metric("Success / failure", f"{count(o.get('successes'))} / {count(o.get('failures'))}")
    cols[5].metric("Costs paid", inr(o.get("costs")))


COLORS = {"SUCCESS": SUCCESS, "FAILURE": FAILURE, "BREAKEVEN": NEUTRAL}


def _style(row: pd.Series) -> list[str]:
    color = COLORS.get(str(row["outcome"]), "")
    return [f"background-color: {color}22" if color else "" for _ in row]


def _trades_table(trades: pd.DataFrame) -> None:
    if trades.empty:
        st.info("This run made no trades.")
        return
    c1, c2, c3 = st.columns(3)
    outcomes = c1.multiselect("Outcome", ["SUCCESS", "FAILURE", "BREAKEVEN"], key="tr.out")
    symbols = c2.multiselect("Symbol", sorted(trades["symbol"].unique()), key="tr.sym")
    reasons = c3.multiselect("Exit reason", sorted(trades["exit_reason"].unique()), key="tr.reason")
    df = trades
    if outcomes:
        df = df[df["outcome"].isin(outcomes)]
    if symbols:
        df = df[df["symbol"].isin(symbols)]
    if reasons:
        df = df[df["exit_reason"].isin(reasons)]
    cols = [
        "symbol",
        "industry",
        "side",
        "entry_time",
        "entry_price",
        "exit_time",
        "exit_price",
        "quantity",
        "net_pnl",
        "return_pct",
        "r_multiple",
        "bars_held",
        "exit_reason",
        "outcome",
        "costs",
    ]
    df = df[[c for c in cols if c in df.columns]].copy()
    for c in ("entry_time", "exit_time"):
        df[c] = df[c].astype(str).str[:16].str.replace("T", " ")
    st.caption(f"{len(df):,} of {len(trades):,} trades")
    st.dataframe(
        df.style.apply(_style, axis=1).format(
            {
                "entry_price": "{:,.2f}",
                "exit_price": "{:,.2f}",
                "net_pnl": "{:,.0f}",
                "return_pct": "{:.2f}",
                "r_multiple": "{:.2f}",
                "costs": "{:,.0f}",
            },
            na_rep="-",
        ),
        use_container_width=True,
        hide_index=True,
        height=460,
    )
    st.download_button("Download CSV", df.to_csv(index=False), "trades.csv", "text/csv")


def _chart(api: ApiClient, rid: str, trades: pd.DataFrame) -> None:
    if trades.empty:
        st.info("No trades to chart.")
        return
    counts = (
        trades.groupby("symbol")["net_pnl"]
        .agg(["count", "sum"])
        .sort_values("count", ascending=False)
    )
    c1, c2, c3, c4, c5 = st.columns([2, 1, 1, 1, 1])
    symbol = c1.selectbox(
        "Symbol",
        list(counts.index),
        format_func=lambda s: f"{s} ({int(counts['count'].loc[s])} trades)",
    )
    pats = c2.toggle(
        "Chart patterns", True, help="Detected on the same bars (confirmed bar shown ★)."
    )
    cdl = c3.toggle("Candlestick patterns", False)
    bars = c4.number_input("Bars loaded", 200, 10000, 1500, 100)
    view = c5.number_input("Bars in view", 50, 2000, 250, 50, help="Drag to pan, scroll to zoom.")
    try:
        with st.spinner("Loading chart..."):
            chart = api.get(
                f"/backtests/{rid}/chart",
                symbol=symbol,
                patterns=pats,
                candlestick_patterns=cdl,
                max_bars=int(bars),
            )
    except ApiError as exc:
        st.error(str(exc))
        return
    if pats and chart["patterns"]:
        kinds = sorted({p["pattern"] for p in chart["patterns"]})
        f1, f2 = st.columns([3, 1])
        keep = f1.multiselect("Draw only these patterns (blank = all)", kinds, key="ch.kinds")
        conf = f2.slider("Min confidence", 0.0, 1.0, 0.5, 0.05, key="ch.conf")
        chart["patterns"] = [
            p
            for p in chart["patterns"]
            if p["confidence"] >= conf and (not keep or p["pattern"] in keep)
        ]
    st.plotly_chart(
        candle_fig(chart, show_patterns=pats, view_bars=int(view)), use_container_width=True
    )
    if chart["patterns"]:
        with st.expander(f"{len(chart['patterns'])} patterns in view"):
            pdf = pd.DataFrame(chart["patterns"])[
                ["confirmed_at", "pattern", "bias", "confidence", "outcome", "level", "target"]
            ]
            st.dataframe(pdf, use_container_width=True, hide_index=True)


def _breakdown(api: ApiClient, rid: str) -> None:
    scope = st.radio(
        "Break down by", ["symbol", "industry", "year", "timeframe", "segment"], horizontal=True
    )
    m = pd.DataFrame(api.get(f"/backtests/{rid}/metrics", scope=scope))
    if m.empty:
        st.info("No breakdown for this run.")
        return
    wide = m.pivot_table(index="scope_key", columns="metric", values="value", aggfunc="first")
    keep = [
        c
        for c in (
            "trades",
            "success_rate",
            "profit_factor",
            "expectancy",
            "net_pnl",
            "avg_return_pct",
        )
        if c in wide.columns
    ]
    st.dataframe(
        wide[keep].sort_values("trades", ascending=False),
        use_container_width=True,
        column_config={
            "success_rate": st.column_config.ProgressColumn(
                "success %", min_value=0, max_value=100, format="%.1f"
            )
        },
    )
