"""BTST page: a saved btst_momentum run replayed with a starting capital, year by year, with
filters to drop weak stocks, sectors or industries and see how the success rate changes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

import pandas as pd
import streamlit as st

from backtestlab.dashboard import theme
from backtestlab.dashboard.charts import equity_fig, profit_bars_fig
from backtestlab.dashboard.client import ApiError
from backtestlab.dashboard.state import fmt, get_api, inr

TOP = 15


def _pct(value: float | None, digits: int = 1, signed: bool = True) -> str:
    if value is None:
        return "-"
    text = f"{value:+,.{digits}f}%" if signed else f"{value:,.{digits}f}%"
    return theme.arrow(text, value) if signed else text


def _delta(new: float | None, old: float | None, unit: str = "pts") -> str:
    if new is None or old is None:
        return ""
    d = new - old
    if abs(d) < 0.05:
        return "same as all stocks"
    cls = theme.sign_class(d)
    return f'<span class="{cls}">{theme.arrow(f"{d:+.1f} {unit}", d)}</span> vs all stocks'


def render() -> None:
    theme.apply()
    api = get_api()
    st.title("BTST")
    theme.hero(
        "Buy today, sell tomorrow",
        "Every signal of <b>btst_momentum</b> bought at the daily close and sold at the next "
        "session's open. One cash pool: each day it is split equally across that day's signals.",
    )
    _rules()
    try:
        runs = api.get("/btst/runs")
    except ApiError as exc:
        st.error(str(exc))
        return
    if not runs:
        st.info(
            "No btst_momentum run saved yet. Run `backtestlab backtest run btst_momentum ... "
            "--fill same_close` first."
        )
        return

    theme.section("Money and frictions")
    c1, c2, c3 = st.columns([3, 2, 2])
    run = c1.selectbox(
        "Run",
        runs,
        format_func=lambda r: f"{r['id']} · {r['trades']:,} trades · {r.get('label') or ''}",
        key="btst.run",
    )
    capital = c2.number_input(
        "Starting capital (₹)", 10_000.0, 1e10, 1_000_000.0, 100_000.0, key="btst.capital"
    )
    compounding = c3.toggle(
        "Reinvest profits", True, key="btst.compound", help="Off: always deploy the start capital."
    )
    e1, e2, e3, e4 = st.columns(4)
    cap = e1.number_input(
        "Max % of pool per stock",
        1.0,
        100.0,
        20.0,
        5.0,
        key="btst.cap",
        help="On days with few signals the rest of the pool stays in cash.",
    )
    liq = e2.number_input(
        "Max % of the stock's traded value",
        0.0,
        100.0,
        1.0,
        0.5,
        key="btst.liq",
        help="Never buy more than this share of the stock's turnover (close x volume) that "
        "day: a big order in a thin stock would move the price. 0: no limit.",
    )
    slip = e3.number_input(
        "Slippage per side (%)",
        0.0,
        5.0,
        0.1,
        0.05,
        key="btst.slip",
        help="Paid on the buy and again on the sell: the gap between the price you assume (the "
        "official close, the official open) and what your order really gets.",
    )
    tax = e4.number_input(
        "Tax on yearly profit (%)",
        0.0,
        60.0,
        20.0,
        5.0,
        key="btst.tax",
        help="Short-term capital gains on listed shares: 20% (15% before 23 Jul 2024). Losses "
        "are carried forward against later years. If you trade often it may be business "
        "income at your slab rate instead: ask a tax adviser.",
    )
    d1, d2 = st.columns(2)
    start = d1.date_input("From", value=None, key="btst.start", help="Blank: whole run.")
    end = d2.date_input("To", value=None, key="btst.end", help="Blank: whole run.")

    body: dict[str, Any] = {
        "run_id": run["id"],
        "capital": capital,
        "compounding": compounding,
        "max_per_stock_pct": cap,
        "max_pct_of_turnover": liq or None,
        "slippage_pct": slip,
        "tax_pct": tax,
    }
    for k, v in (("start", start), ("end", end)):
        if isinstance(v, date):
            body[k] = v.isoformat()
    body |= _filters(api, body)
    try:
        with st.spinner("Replaying trades..."):
            res = api.post("/btst", body)
    except ApiError as exc:
        st.error(str(exc))
        return
    _show(res)


def _filters(api: Any, body: dict[str, Any]) -> dict[str, Any]:
    """Filter controls; the stock list comes from an unfiltered replay of the same run."""
    key = "btst.stocks"
    if st.session_state.get(f"{key}.run") != body["run_id"]:
        st.session_state[key] = api.post("/btst", {"run_id": body["run_id"]})["stocks"]
        st.session_state[f"{key}.run"] = body["run_id"]
    stocks = st.session_state[key]
    symbols = [s["symbol"] for s in stocks]
    sectors = sorted({s["sector"] for s in stocks})
    industries = sorted({s["industry"] for s in stocks})

    theme.section("Filter out stocks")
    f1, f2, f3 = st.columns([2, 2, 3])
    on = f1.toggle("Drop low success-rate stocks", False, key="btst.weak_on")
    min_success = f2.slider(
        "Min success rate %", 0, 100, 50, 5, key="btst.min_success", disabled=not on
    )
    min_trades = f3.slider(
        "...judged only on stocks with at least N trades",
        1,
        50,
        10,
        key="btst.min_trades",
        disabled=not on,
    )
    g1, g2 = st.columns(2)
    ex_sectors = g1.multiselect("Exclude sectors", sectors, key="btst.ex_sectors")
    ex_industries = g2.multiselect("Exclude industries", industries, key="btst.ex_industries")
    ex_symbols = st.multiselect("Exclude stocks", symbols, key="btst.ex_symbols")
    out: dict[str, Any] = {
        "exclude_symbols": ex_symbols,
        "exclude_sectors": ex_sectors,
        "exclude_industries": ex_industries,
    }
    if on:
        out |= {"min_success_pct": float(min_success), "min_trades": int(min_trades)}
        st.markdown(
            '<div class="bl-note">Stocks are judged by their success rate in this same run, so '
            "the filtered result is in-sample: it shows what dropping them does, not what it "
            "would have earned live.</div>",
            unsafe_allow_html=True,
        )
    return out


def _show(res: dict[str, Any]) -> None:
    r = res["result"]
    s, base = r["summary"], res["baseline"]
    capital = res["capital"]
    filtered = bool(res["excluded"])
    if filtered:
        names = ", ".join(res["excluded"][:25]) + (" ..." if len(res["excluded"]) > 25 else "")
        st.caption(f"Excluded {len(res['excluded'])} stocks: {names}")
    if not s.get("trades"):
        st.warning("No trades left after the filters.")
        return

    theme.section("Final outcome")
    theme.cards(
        [
            {
                "title": "Final amount",
                "value": inr(s["final"]),
                "tone": theme.sign_class(s["profit"]),
                "lines": [
                    f"Started with <b>{inr(capital)}</b>",
                    f"Profit after tax <b>{theme.arrow(inr(s['profit']), s['profit'])}</b>",
                    f"Tax paid <b>{inr(s['tax_paid'])}</b>",
                    f"{s['first']} → {s['last']}",
                ],
            },
            {
                "title": "Return",
                "value": _pct(s["return_pct"], 0),
                "tone": theme.sign_class(s["return_pct"]),
                "lines": [
                    f"CAGR <b>{_pct(s['cagr_pct'])}</b>",
                    f'Max drawdown <span class="neg">{_pct(s["max_drawdown_pct"])}</span>',
                    f"Profit factor <b>{fmt(s['profit_factor'])}</b>",
                ],
            },
            {
                "title": "Success rate (after costs)",
                "value": _pct(s["success_pct"], 1, signed=False),
                "lines": [
                    _delta(s["success_pct"], base["success_pct"]) if filtered else "all stocks",
                    f"Gross (next open above buy) <b>{_pct(s['gross_success_pct'], 1, False)}</b>",
                    f"Avg net return per trade <b>{_pct(s['avg_net_ret_pct'], 2)}</b>",
                ],
            },
            {
                "title": "Trades",
                "value": f"{s['trades']:,}",
                "lines": [
                    f"<b>{s['stocks']}</b> stocks · <b>{s['days']:,}</b> signal days",
                    f"Avg <b>{inr(s['avg_invested'])}</b> per trade · max "
                    f"<b>{inr(s['max_invested'])}</b>",
                    f"<b>{s['liquidity_capped_trades']:,}</b> trades cut to the traded-value cap",
                    f"All stocks: <b>{base['trades']:,}</b> trades, "
                    f"<b>{_pct(base['success_pct'], 1, False)}</b> success",
                ],
            },
        ]
    )
    if filtered:
        _comparison(s, base)

    theme.section("Year by year")
    theme.table(
        [
            "Year",
            "Start",
            "Trading profit",
            "Tax",
            "End",
            "Return",
            "Trades",
            "Success",
            "Avg/trade",
        ],
        [
            [
                str(y["year"]),
                inr(y["start"]),
                (theme.arrow(inr(y["profit"]), y["profit"]), theme.sign_class(y["profit"])),
                (inr(-y["tax"]) if y["tax"] else "-", "neg" if y["tax"] else "dim"),
                inr(y["end"]),
                (_pct(y["return_pct"]), theme.sign_class(y["return_pct"])),
                f"{y['trades']:,}",
                _pct(y["success_pct"], 1, signed=False),
                (_pct(y["avg_ret_pct"], 2), theme.sign_class(y["avg_ret_pct"])),
            ]
            for y in r["by_year"]
        ],
    )
    st.markdown(
        '<div class="bl-note">Profit counts in the year a trade is sold; tax is paid at the year '
        "end on profit after losses carried forward. Avg/trade is the average return per trade "
        "after charges and slippage.</div>",
        unsafe_allow_html=True,
    )
    _why_big_years(r["by_year"])
    _reality(res)
    theme.section("Pool value")
    points = [{"time": p["date"], **p} for p in r["equity"]]
    st.plotly_chart(equity_fig(points, capital), use_container_width=True)

    theme.section(f"Top {TOP} and bottom {TOP} stocks by profit")
    a, b = st.columns(2)
    by_symbol = r["by_symbol"]
    with a:
        st.plotly_chart(profit_bars_fig(by_symbol[:TOP], "#34d399"), use_container_width=True)
    with b:
        st.plotly_chart(profit_bars_fig(by_symbol[-TOP:], "#34d399"), use_container_width=True)

    c, d = st.columns(2)
    with c:
        theme.section("By sector")
        _group_table(r["by_sector"], "sector")
    with d:
        theme.section("By industry")
        _group_table(r["by_industry"], "industry")

    theme.section("Every stock")
    sort = st.radio(
        "Sort by",
        ["profit", "success_pct", "trades"],
        format_func={"profit": "Profit", "success_pct": "Success rate", "trades": "Trades"}.get,
        horizontal=True,
        key="btst.sort",
    )
    rows = sorted(by_symbol, key=lambda x: x[sort] or 0, reverse=True)
    _group_table(rows, "symbol", height=520)
    st.download_button(
        "Download stock table CSV",
        pd.DataFrame(rows).to_csv(index=False),
        f"btst-{res['run_id']}-stocks.csv",
        "text/csv",
    )
    _caveats()


def _rules() -> None:
    theme.section("How a trade works")
    theme.table(
        ["Step", "Rule"],
        [
            ["Scan (daily candle)", "RSI(14) > 65"],
            ["", "Volume at least 2x the average volume of the previous 10 sessions"],
            ["", "Open above yesterday's open, close above yesterday's close"],
            ["", "Today's high ≥ 90% of the highest high of the last 250 sessions"],
            ["Buy", "At the day's closing price (stands in for 3:10-3:15 PM)"],
            [("Stop loss", "neg"), ("None: the video gives no stop-loss rule", "neg")],
            [("Target", "neg"), ("None: no profit target", "neg")],
            ["Sell", "At the next session's opening price, whatever it is"],
            ["Holding", "One night: every position is closed before the next entries"],
        ],
    )


def _why_big_years(years: list[dict[str, Any]]) -> None:
    good = sorted(years, key=lambda y: y["avg_ret_pct"], reverse=True)[:2]
    if not good:
        return
    names = " and ".join(str(y["year"]) for y in good)
    st.markdown(
        f'<div class="bl-note"><b>Why {names} stand out.</b> Those years had the most signals '
        "and the strongest overnight gaps: "
        + "; ".join(
            f"{y['year']}: {y['trades']:,} trades, {y['success_pct']:.0f}% successful, "
            f"{y['avg_ret_pct']:+.2f}% per trade"
            for y in good
        )
        + ". With compounding, a pool that earns that much on most days multiplies quickly "
        "(0.5% a day for 240 days is about 3.3x). It is the post-COVID momentum market, not a "
        "data error: the trades match the stored candles. Weak years (2016, 2018-19, 2025-26) "
        "give it back.</div>",
        unsafe_allow_html=True,
    )


def _reality(res: dict[str, Any]) -> None:
    capital = res["capital"]
    theme.section("Reality check: from the ideal to your settings")
    theme.table(
        ["Assumption added", "Final amount", "CAGR", "Success", "Avg/trade", "Max drawdown"],
        [
            [
                c["step"],
                (inr(c["final"]), theme.sign_class((c["final"] or 0) - capital)),
                (_pct(c["cagr_pct"]), theme.sign_class(c["cagr_pct"])),
                _pct(c["success_pct"], 1, signed=False),
                (_pct(c["avg_net_ret_pct"], 2), theme.sign_class(c["avg_net_ret_pct"])),
                (_pct(c["max_drawdown_pct"]), "neg"),
            ]
            for c in res["reality_check"]
        ],
    )
    st.markdown(
        '<div class="bl-note">Each row keeps the assumptions above it. The first row is the '
        "frictionless figure: the whole pool in a few stocks every night at exactly the close "
        "and the open, no slippage, no tax. The average trade earns only a few tenths of a "
        "percent, so small costs per trade decide whether compounding multiplies the pool or "
        "shrinks it.</div>",
        unsafe_allow_html=True,
    )
    theme.section("How sensitive is it to slippage?")
    theme.table(
        ["Slippage per side", "Final amount", "CAGR", "Success", "Avg/trade", "Max drawdown"],
        [
            [
                f"{c['slippage_pct']:g}%",
                (inr(c["final"]), theme.sign_class((c["final"] or 0) - capital)),
                (_pct(c["cagr_pct"]), theme.sign_class(c["cagr_pct"])),
                _pct(c["success_pct"], 1, signed=False),
                (_pct(c["avg_net_ret_pct"], 2), theme.sign_class(c["avg_net_ret_pct"])),
                (_pct(c["max_drawdown_pct"]), "neg"),
            ]
            for c in res["slippage"]
        ],
    )
    st.markdown(
        '<div class="bl-note">Other settings as chosen above. Selling in the 9:00-9:08 pre-open '
        "auction gets the official open; buying at 3:10-3:15 PM does not get the official close "
        "(NSE's close is the average price of the last 30 minutes), so the true entry can be "
        "better or worse than this test assumes.</div>",
        unsafe_allow_html=True,
    )


def _caveats() -> None:
    theme.section("What this test cannot see")
    st.markdown(
        '<div class="bl-note"><ul>'
        "<li><b>Entry timing.</b> The scan uses the full day's candle and buys at the close. "
        "Live you scan at 3:10 PM with the volume and price known then, and buy at 3:15. "
        "Testing that needs 5-minute data.</li>"
        "<li><b>Survivorship bias.</b> The stock list is today's NIFTY 500, so it is full of "
        "stocks that did well (RVNL, IRFC...). Stocks that dropped out of the index are "
        "missing.</li>"
        "<li><b>Gap risk.</b> There is no stop loss, so a bad overnight gap (-18% was the "
        "worst) is taken in full.</li>"
        "<li><b>Costs used.</b> Zerodha delivery charges (STT, exchange, SEBI, stamp, GST, DP) "
        "are in every trade; slippage, the traded-value cap and tax are set above.</li>"
        "</ul></div>",
        unsafe_allow_html=True,
    )


def _comparison(s: dict[str, Any], base: dict[str, Any]) -> None:
    rows: list[tuple[str, str, Callable[[Any], str]]] = [
        ("Trades", "trades", lambda v: f"{v:,}"),
        ("Stocks", "stocks", lambda v: f"{v:,}"),
        ("Success rate", "success_pct", lambda v: _pct(v, 1, False)),
        ("Gross success rate", "gross_success_pct", lambda v: _pct(v, 1, False)),
        ("Avg net return / trade", "avg_net_ret_pct", lambda v: _pct(v, 2)),
        ("Final amount", "final", inr),
        ("CAGR", "cagr_pct", _pct),
        ("Max drawdown", "max_drawdown_pct", _pct),
        ("Profit factor", "profit_factor", fmt),
    ]
    theme.table(
        ["", "All stocks", "After filters"],
        [[label, f(base.get(k)), (f(s.get(k)), "pos")] for label, k, f in rows],
    )


def _group_table(rows: list[dict[str, Any]], key: str, height: int | None = None) -> None:
    theme.table(
        [key.title(), "Trades", "Success", "Gross success", "Avg net ret", "Profit", "PF"],
        [
            [
                (g[key], "pos" if key == "symbol" else ""),
                f"{g['trades']:,}",
                _pct(g["success_pct"], 1, signed=False),
                (_pct(g["gross_success_pct"], 1, signed=False), "dim"),
                (_pct(g["avg_net_ret_pct"], 2), theme.sign_class(g["avg_net_ret_pct"])),
                (theme.arrow(inr(g["profit"]), g["profit"]), theme.sign_class(g["profit"])),
                fmt(g["profit_factor"]),
            ]
            for g in rows
        ],
        height=height or 420,
    )
