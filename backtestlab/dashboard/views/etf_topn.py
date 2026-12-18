"""ETF Top-N page: the EMA 9/26 + RSI trend strategy traded on the day's 10 / 20 / 30 / 40 / 50
most-traded ETFs, each category from its own fund. Shows how the fund grew every year, and every
trade with its win / loss."""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
import streamlit as st

from backtestlab.dashboard import theme
from backtestlab.dashboard.charts import (
    BENCH_COLOR,
    TOPN_COLORS,
    pnl_hist_fig,
    topn_curves_fig,
    yearly_growth_fig,
)
from backtestlab.dashboard.client import ApiError
from backtestlab.dashboard.state import fmt, get_api, inr

TOPS = [10, 20, 30, 40, 50]
CLASSES = ["EQUITY", "COMMODITY", "DEBT", "GLOBAL INDICES", "HYBRID"]
RANK = {
    "That day's traded value": 1,
    "5-day average traded value": 5,
    "20-day average traded value": 20,
}
SHOW = {"All trades": None, "Wins": "WIN", "Losses": "LOSS", "Open": "OPEN"}


def render() -> None:
    theme.apply()
    api = get_api()
    st.title("ETF Top-N")
    theme.hero(
        "EMA 9/26 cross + RSI on the most-traded ETFs",
        "<b>Buy</b> when the daily EMA 9 crosses above EMA 26 while RSI(14) &gt; 50, but only if "
        "the ETF is among the day's <b>N most-traded ETFs</b> (traded value = close x volume). "
        "<b>Sell</b> when EMA 9 crosses back below EMA 26. Orders fill at the next day's open. "
        "Each category starts its own fund and holds at most N ETFs, each bought with "
        "1/N of the fund.",
    )
    with st.expander("Settings", expanded=False):
        c1, c2, c3 = st.columns([2, 3, 3])
        capital = c1.number_input(
            "Starting fund (₹)", 10_000.0, 1e10, 1_000_000.0, 100_000.0, key="tn.capital"
        )
        tops = c2.multiselect("Categories (Top N)", TOPS, TOPS, key="tn.tops")
        rank = c3.selectbox("Rank ETFs by", list(RANK), key="tn.rank")
        c4, c5, c6 = st.columns([4, 2, 2])
        classes = c4.multiselect(
            "ETF classes",
            CLASSES,
            CLASSES,
            key="tn.classes",
            help="Liquid / debt ETFs are always among the most traded but barely move; "
            "drop DEBT to keep their small whipsaw trades out.",
        )
        start = c5.date_input("From", value=None, key="tn.start", help="Blank: all stored data.")
        end = c6.date_input("To", value=None, key="tn.end", help="Blank: up to the last bar.")
        costs = st.checkbox("Deduct Zerodha delivery charges", True, key="tn.costs")
        run = st.button("Run backtest", type="primary", disabled=not (tops and classes))

    body: dict[str, Any] = {
        "capital": capital,
        "tops": sorted(tops),
        "rank_days": RANK[rank],
        "costs": costs,
        "asset_classes": None if set(classes) == set(CLASSES) else classes,
    }
    for key, value in (("start", start), ("end", end)):
        if value:
            body[key] = value.isoformat() if isinstance(value, date) else str(value)
    if run or ("tn.result" not in st.session_state and tops and classes):
        try:
            with st.spinner("Backtesting every ETF..."):
                st.session_state["tn.result"] = api.post("/etf-topn", body)
                st.session_state["tn.body"] = body
        except ApiError as exc:
            st.error(str(exc))
            return
    res = st.session_state.get("tn.result")
    if res:
        if st.session_state.get("tn.body") != body:
            st.info("Settings changed: press **Run backtest** to update the results.")
        _show(res)


def _pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "-"
    return theme.arrow(f"{value:+,.{digits}f}%", value)


def _signed(value: float | None) -> tuple[str, str]:
    if value is None:
        return ("-", "dim")
    return (theme.arrow(f"{value:+,.0f}", value), theme.sign_class(value))


def _show(res: dict[str, Any]) -> None:  # noqa: PLR0915
    results = res["results"]
    capital = res["capital"]
    bench = res.get("benchmark")
    st.caption(
        f"{res['etfs']} ETFs · {res['first_day']} to {res['last_day']} · "
        f"ranked by {'that day' if res['rank_days'] == 1 else str(res['rank_days']) + '-day avg'}"
        f" traded value · charges {'on' if res['costs'] else 'off'}"
    )
    if res["missing"]:
        st.warning(f"No stored daily data (skipped): {', '.join(res['missing'])}")

    best = max(results, key=lambda r: r["summary"]["final_value"])
    cards = []
    for i, r in enumerate(results):
        s = r["summary"]
        cards.append(
            {
                "title": f"Top {r['top_n']} ETFs",
                "value": inr(s["final_value"]),
                "tone": theme.sign_class(s["total_return_pct"]),
                "color": TOPN_COLORS[i % len(TOPN_COLORS)],
                "lines": [
                    f'<span class="{theme.sign_class(s["total_return_pct"])}">'
                    f"{_pct(s['total_return_pct'])}</span> · CAGR <b>{_pct(s['cagr_pct'])}</b>"
                    + ('<span class="bl-badge">best</span>' if r is best else ""),
                    f"<b>{s['trades']}</b> trades · <span class='pos'>{s['wins']} won</span> · "
                    f"<span class='neg'>{s['losses']} lost</span> · {s['open']} open",
                    f"Win rate <b>{fmt(s['win_rate_pct'], 1, '%')}</b> · profit factor "
                    f"<b>{fmt(s['profit_factor'])}</b>",
                    f'Max drawdown <span class="neg">{_pct(s["max_drawdown_pct"])}</span>',
                ],
            }
        )
    if bench:
        cards.append(
            {
                "title": f"{bench['symbol']} buy & hold",
                "value": inr(bench["final_value"]),
                "tone": theme.sign_class(bench["total_return_pct"]),
                "color": BENCH_COLOR,
                "lines": [
                    f"{_pct(bench['total_return_pct'])} · CAGR <b>{_pct(bench['cagr_pct'])}</b>",
                    "The market, for comparison",
                    "No charges",
                ],
            }
        )
    theme.cards(cards)

    theme.section(f"How {inr(capital)} grew")
    st.plotly_chart(topn_curves_fig(results, capital, bench), use_container_width=True)

    theme.section("Fund value at the end of each year")
    st.plotly_chart(yearly_growth_fig(results, capital, bench), use_container_width=True)
    years = sorted({y["year"] for r in results for y in r["yearly"]})
    by = {r["top_n"]: {y["year"]: y for y in r["yearly"]} for r in results}
    bench_by = {y["year"]: y for y in bench["yearly"]} if bench else {}
    cols = ["Year"] + [f"Top {r['top_n']}" for r in results] + ([bench["symbol"]] if bench else [])
    rows = []
    for yr in years:
        row: list[Any] = [str(yr)]
        for r in results:
            y = by[r["top_n"]].get(yr)
            row.append(
                (
                    f"{inr(y['end_value'])}  ({y['return_pct']:+.1f}%)",
                    theme.sign_class(y["return_pct"]),
                )
                if y
                else ("-", "dim")
            )
        if bench:
            b = bench_by.get(yr)
            row.append((f"{inr(b['end_value'])}  ({b['return_pct']:+.1f}%)", "dim") if b else "-")
        rows.append(row)
    theme.table(cols, rows)
    st.markdown(
        '<div class="bl-note">Value on the last trading day of each year, open positions marked '
        "at that day's close; the % is that year's return. The first year is a few weeks "
        "(the stored daily data starts in December).</div>",
        unsafe_allow_html=True,
    )

    theme.section("Compare categories")
    theme.table(
        [
            "Category",
            "Final value",
            "Return",
            "CAGR",
            "Max DD",
            "Trades",
            "Wins",
            "Losses",
            "Win rate",
            "Avg win",
            "Avg loss",
            "Profit factor",
            "Avg days",
            "Invested",
            "Skipped (full)",
            "Charges",
        ],
        [
            [
                (f"Top {r['top_n']}", "pos"),
                inr(r["summary"]["final_value"]),
                (
                    _pct(r["summary"]["total_return_pct"]),
                    theme.sign_class(r["summary"]["total_return_pct"]),
                ),
                (_pct(r["summary"]["cagr_pct"]), theme.sign_class(r["summary"]["cagr_pct"])),
                (_pct(r["summary"]["max_drawdown_pct"]), "neg"),
                r["summary"]["trades"],
                (r["summary"]["wins"], "pos"),
                (r["summary"]["losses"], "neg"),
                fmt(r["summary"]["win_rate_pct"], 1, "%"),
                (_pct(r["summary"]["avg_win_pct"], 2), "pos"),
                (_pct(r["summary"]["avg_loss_pct"], 2), "neg"),
                fmt(r["summary"]["profit_factor"]),
                fmt(r["summary"]["avg_days_held"], 1),
                (fmt(r["summary"]["avg_invested_pct"], 0, "%"), "dim"),
                (r["summary"]["skipped_no_slot"], "dim"),
                (f"{r['summary']['charges']:,.0f}", "dim"),
            ]
            for r in results
        ],
    )
    st.markdown(
        '<div class="bl-note">Win = profit after charges above zero. Invested = average share of '
        "the fund in ETFs (the rest waits in cash). Skipped = signals that came when all N slots "
        "were full.</div>",
        unsafe_allow_html=True,
    )

    theme.section("Trades")
    pick = st.radio(
        "Category",
        [r["top_n"] for r in results],
        format_func=lambda n: f"Top {n}",
        horizontal=True,
        key="tn.pick",
    )
    one = next(r for r in results if r["top_n"] == pick)
    s = one["summary"]
    a, b = st.columns([3, 2])
    with a:
        st.plotly_chart(pnl_hist_fig(one["trades"]), use_container_width=True)
    with b:
        theme.table(
            ["Year", "Trades", "Wins", "Losses", "Profit"],
            [
                [
                    str(y["year"]),
                    y["trades"],
                    (y["wins"], "pos"),
                    (y["losses"], "neg"),
                    _signed(y["profit"]),
                ]
                for y in one["yearly"]
            ],
        )
        st.caption(
            f"Best trade ₹{fmt(s['best_trade'], 0)} · worst ₹{fmt(s['worst_trade'], 0)} · "
            "profit counts in the year a trade is sold."
        )

    show = st.radio("Show", list(SHOW), horizontal=True, key="tn.show")
    want = SHOW[show]
    trades = [t for t in one["trades"] if want is None or t["status"] == want]
    syms = sorted({t["symbol"] for t in one["trades"]})
    chosen = st.multiselect("ETFs", syms, key=f"tn.syms.{pick}", placeholder="All ETFs")
    if chosen:
        trades = [t for t in trades if t["symbol"] in chosen]
    st.caption(f"{len(trades)} of {len(one['trades'])} trades (newest first)")
    theme.table(
        [
            "Status",
            "ETF",
            "Class",
            "Signal",
            "Rank",
            "Traded ₹Cr",
            "Bought",
            "Buy",
            "Units",
            "Invested",
            "Sold",
            "Sell",
            "Days",
            "Charges",
            "P&L",
            "P&L %",
        ],
        [
            [
                (theme.chip(t["status"]), "raw"),
                (t["symbol"], "pos"),
                (t["asset_class"].title(), "dim"),
                (t["signal_date"], "dim"),
                t["rank"],
                (f"{t['traded_value_cr']:,.1f}", "dim"),
                t["entry_date"],
                f"{t['entry_price']:,.2f}",
                t["units"],
                f"{t['invested']:,.0f}",
                t["exit_date"] or ("open", "dim"),
                f"{t['exit_price']:,.2f}",
                t["days_held"],
                (f"{t['charges']:,.0f}", "dim"),
                _signed(t["pnl"]),
                (_pct(t["pnl_pct"], 2), theme.sign_class(t["pnl_pct"])),
            ]
            for t in reversed(trades)
        ],
        height=520,
    )
    st.download_button(
        f"Download Top {pick} trades CSV",
        pd.DataFrame(one["trades"]).to_csv(index=False),
        f"etf-top{pick}-trades.csv",
        "text/csv",
    )
