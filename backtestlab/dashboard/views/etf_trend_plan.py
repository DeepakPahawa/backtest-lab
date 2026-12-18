"""ETF Trend Plan page: EMA 9/26 cross + RSI + Nifty above its SMA, one fund across all ETFs.

Pick the starting amount, how much of the fund each trade uses, the profit target and which ETFs
to leave out; see the income per month and per year and every signal, with the ones the fund
could not take marked in red."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from html import escape
from typing import Any

import streamlit as st

from backtestlab.dashboard import theme
from backtestlab.dashboard.charts import income_fig
from backtestlab.dashboard.client import ApiError
from backtestlab.dashboard.state import get_api, inr

SIZES = [100, 50, 33.33, 25, 20, 10, 5]
TARGETS = [5.0, 4.5, 4.0, 3.0, 2.0, 1.0]
SHOW = ["All signals", "Taken", "Missed (red)", "Open / pending"]


def render() -> None:
    theme.apply()
    api = get_api()
    st.title("ETF Trend Plan")
    theme.hero(
        "EMA 9/26 cross + RSI + Nifty above its SMA, on every ETF",
        "<b>Buy</b> at the next open when, on a daily close, EMA 9 crosses above "
        "EMA 26, RSI(14) "
        "is above the level you set <i>and</i> the Nifty (NIFTYBEES) closes above its 50-day SMA. "
        "<b>Sell</b> at the target you pick, no stop. One fund, so a signal that finds no free "
        "cash (or an ETF already held) is <b>missed</b> and shown in red.",
    )
    with st.expander("Settings", expanded=True):
        c1, c2, c3 = st.columns(3)
        capital = c1.number_input(
            "Starting amount (₹)", 10_000.0, 1e10, 1_000_000.0, 100_000.0, key="tp.capital"
        )
        size = c2.selectbox(
            "Each trade uses (% of fund)", SIZES, 0, format_func=lambda v: f"{v}%", key="tp.size"
        )
        target = c3.selectbox(
            "Sell at target", TARGETS, 0, format_func=lambda v: f"+{v:g}%", key="tp.target"
        )
        c6, c7, c9, c10 = st.columns(4)
        opts = api.get("/etf-trend-plan/options")
        names = [x["name"] for x in opts["strategies"]]
        strategy = c6.selectbox(
            "Strategy",
            names,
            names.index(opts["default_strategy"]) if opts["default_strategy"] in names else 0,
            key="tp.strategy",
            help="Any saved daily rule strategy gives the buy signal (its default parameters).",
        )
        sma = c7.number_input("Nifty SMA length", 2, 400, 50, 5, key="tp.sma")
        start = c9.date_input("From", value=None, key="tp.start", help="Blank: all stored data.")
        end = c10.date_input("To", value=None, key="tp.end", help="Blank: up to the last bar.")
        c11, c12 = st.columns(2)
        nifty_on = c11.checkbox("Require Nifty above its SMA", True, key="tp.nifty")
        costs = c12.checkbox("Deduct Zerodha delivery charges", True, key="tp.costs")
        etfs = _etf_list(api)
        picked = _picker(etfs)
        run = st.button("Run", type="primary", disabled=not picked)

    body: dict[str, Any] = {
        "capital": capital,
        "position_pct": size,
        "target_pct": target,
        "strategy": strategy,
        "nifty_sma": int(sma),
        "nifty_filter": nifty_on,
        "costs": costs,
        "symbols": picked,
    }
    for key, value in (("start", start), ("end", end)):
        if value:
            body[key] = value.isoformat() if isinstance(value, date) else str(value)
    if run or ("tp.result" not in st.session_state and picked):
        try:
            with st.spinner("Simulating every ETF..."):
                st.session_state["tp.result"] = api.post("/etf-trend-plan", body)
                st.session_state["tp.body"] = body
        except ApiError as exc:
            st.error(str(exc))
            return
    res = st.session_state.get("tp.result")
    if res:
        if st.session_state.get("tp.body") != body:
            st.info("Settings changed: press **Run** to update the results.")
        _show(res)


def _period_table(periods: list[dict[str, Any]]) -> None:
    """Profit or loss of every year / month, with a total row."""

    def result(income: float, trades: int) -> tuple[str, str]:
        if income > 0:
            return ("Profit", "pos")
        if income < 0:
            return ("Loss", "neg")
        return ("Even" if trades else "-", "")

    rows: list[list[Any]] = [
        [
            p["period"],
            inr(p["start_value"]),
            (inr(p["income"]), theme.sign_class(p["income"])),
            inr(p["end_value"]),
            result(p["income"], p["trades"]),
            p["trades"],
            f"{p['wins']}/{p['losses']}",
            (f"{p['return_pct']:+.2f}%", theme.sign_class(p["return_pct"])),
        ]
        for p in periods
    ]
    total = sum(p["income"] for p in periods)
    wins = sum(p["wins"] for p in periods)
    trades = sum(p["trades"] for p in periods)
    rows.append(
        [
            "Total",
            inr(periods[0]["start_value"]) if periods else "-",
            (inr(total), theme.sign_class(total)),
            inr(periods[-1]["end_value"]) if periods else "-",
            result(total, trades),
            trades,
            f"{wins}/{trades - wins}",
            "-",
        ]
    )
    theme.table(
        [
            "Period",
            "Pool before",
            "Profit / loss",
            "Pool after",
            "Result",
            "Trades",
            "W / L",
            "Return",
        ],
        rows,
    )


def _etf_list(api: Any) -> list[dict[str, Any]]:
    if "tp.etf_list" not in st.session_state:
        st.session_state["tp.etf_list"] = api.get("/etf-trend-plan/etfs")
    out: list[dict[str, Any]] = st.session_state["tp.etf_list"]
    return out


def _picker(etfs: list[dict[str, Any]]) -> list[str]:
    """Three presets plus a list to select or deselect any ETF."""
    everything = [e["symbol"] for e in etfs]
    presets = {
        "My list": [e["symbol"] for e in etfs if e["in_my_list"]],
        "Include all ETFs": everything,
        "Exclude gold and silver ETFs": [e["symbol"] for e in etfs if not e["kind"]],
        "Exclude commodity ETFs": [e["symbol"] for e in etfs if e["asset_class"] != "COMMODITY"],
    }
    st.session_state.setdefault("tp.etfs", everything)
    cols = st.columns(len(presets))
    for col, (label, symbols) in zip(cols, presets.items(), strict=True):
        if col.button(label, key=f"tp.preset.{label}"):
            st.session_state["tp.etfs"] = symbols
    info = {e["symbol"]: e for e in etfs}
    picked: list[str] = st.multiselect(
        f"ETFs to trade ({len(everything)} available; click to remove or add)",
        everything,
        key="tp.etfs",
        format_func=lambda s: f"{s} · {info[s]['asset_class'].title() or '-'}",
    )
    st.caption(f"{len(picked)} of {len(everything)} ETFs selected")
    return picked


def _show(res: dict[str, Any]) -> None:
    s = res["summary"]
    cap = res["request"]["capital"]
    st.caption(
        f"{res['slots']} trade(s) open at a time · {res['etfs']} ETFs traded "
        f"({res['excluded']} excluded) · "
        f"{s['first_day']} to {s['last_day']}"
    )
    if res["missing"]:
        st.warning(f"No stored daily data (skipped): {', '.join(res['missing'])}")
    theme.cards(
        [
            {
                "title": "Fund value",
                "value": inr(s["final_value"]),
                "tone": theme.sign_class(s["profit"]),
                "lines": [
                    f"{theme.arrow(f'{s["total_return_pct"]:+,.1f}%', s['profit'])} on "
                    f"{inr(cap)} · CAGR <b>{s['cagr_pct']}%</b>",
                    f"Max drawdown <b>{s['max_drawdown_pct']}%</b>",
                ],
            },
            {
                "title": "Trades taken",
                "value": f"{s['taken']}",
                "lines": [
                    f"<span class='pos'>{s['wins']} won</span> · "
                    f"<span class='neg'>{s['losses']} lost</span> · {s['open']} open",
                    f"Win rate <b>{_num(s['win_rate_pct'])}%</b>",
                ],
            },
            {
                "title": "Signals missed",
                "value": f"{s['missed']}",
                "tone": "neg" if s["missed"] else "",
                "lines": [f"{escape(k)}: <b>{v}</b>" for k, v in s["missed_by_reason"].items()]
                or ["None"],
            },
            {
                "title": "Income (closed trades)",
                "value": inr(s["realised_income"]),
                "tone": theme.sign_class(s["realised_income"]),
                "lines": [f"Charges {inr(s['charges'])}", f"Avg invested {s['avg_invested_pct']}%"],
            },
        ]
    )
    for title, key, label in (
        ("Income by year", "yearly", "Yearly income"),
        ("Income by month", "monthly", "Monthly income"),
    ):
        theme.section(title)
        st.plotly_chart(income_fig(res[key], label), use_container_width=True)
        _period_table(res[key])
    _trades(res["trades"])


def _trades(trades: list[dict[str, Any]]) -> None:
    theme.section("Every signal: taken or missed")
    show = st.radio("Show", SHOW, horizontal=True, key="tp.show")
    keep: Callable[[dict[str, Any]], bool] = {
        "All signals": lambda t: True,
        "Taken": lambda t: t["taken"] and t["status"] != "PENDING",
        "Missed (red)": lambda t: t["status"] == "MISSED",
        "Open / pending": lambda t: t["status"] in ("OPEN", "PENDING"),
    }[show]
    rows = [t for t in trades if keep(t)]
    st.caption(f"{len(rows)} signals, newest first")
    st.download_button("Download all as CSV", _csv(rows), "etf_trend_plan_trades.csv", "text/csv")
    out = []
    for t in rows[::-1]:
        missed = t["status"] == "MISSED"
        red = "neg" if missed else ""
        status = "<span class='neg'><b>✖ NOT TAKEN</b></span>" if missed else escape(t["status"])
        out.append(
            [
                (t["signal_date"], red),
                (t["symbol"], red),
                (status, "raw"),
                (t["entry_date"] or "-", red),
                (f"{t['entry_price']:,.2f}" if t["entry_price"] else "-", red),
                (f"{t['units']:,}" if t["units"] else "-", red),
                (inr(t["pool_before"]) if t["pool_before"] is not None else "-", red),
                (inr(t["invested"]) if t["invested"] else "-", red),
                (
                    f"{t['invested'] / t['pool_before'] * 100:.2f}%"
                    if t["invested"] and t["pool_before"]
                    else "-",
                    red,
                ),
                (t["exit_date"] or ("-" if not missed else "not hit"), red),
                (f"{t['exit_price']:,.2f}" if t["exit_price"] else "-", red),
                (
                    f"{t['pnl_pct']:+.2f}%" if t["pnl_pct"] is not None else "-",
                    red or theme.sign_class(t["pnl_pct"]),
                ),
                (inr(t["pnl"]) if t["pnl"] is not None else "-", red or theme.sign_class(t["pnl"])),
                (inr(t["pool_after"]) if t["pool_after"] is not None else "-", red),
                (t["reason"] or "", red),
            ]
        )
    theme.table(
        [
            "Signal",
            "ETF",
            "Status",
            "Buy date",
            "Buy ₹",
            "Units",
            "Pool before buy",
            "Invested in trade",
            "% of pool",
            "Exit date",
            "Exit ₹",
            "P&L %",
            "P&L",
            "Pool after",
            "Why missed / note",
        ],
        out,
        height=620,
    )
    st.caption(
        "Missed rows show what the trade would have done (entry at that open, exit at the "
        "target) but did not affect the fund."
    )


def _csv(rows: list[dict[str, Any]]) -> str:
    import pandas as pd

    return str(pd.DataFrame(rows).to_csv(index=False))


def _num(value: float | None) -> str:
    return "-" if value is None else f"{value:g}"
