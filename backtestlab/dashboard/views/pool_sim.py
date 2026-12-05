"""Pool simulation page: run a rule strategy's signals through one shared cash pool at +2 / 3 /
4 / 5 % profit targets. All free cash is split equally across each day's signals."""

from __future__ import annotations

from datetime import date
from typing import Any

import streamlit as st

from backtestlab.dashboard import theme
from backtestlab.dashboard.charts import POOL_COLORS, pool_curves_fig, profit_bars_fig
from backtestlab.dashboard.client import ApiError
from backtestlab.dashboard.forms import universe_picker
from backtestlab.dashboard.state import fmt, get_api, inr

SIZING = {
    "All free cash, split equally across the day's signals": "split_all",
    "Split equally, max 50% of free cash per signal (spec default)": "split_half",
}
TARGETS = [2, 3, 4, 5]


def render() -> None:
    theme.apply()
    api = get_api()
    st.title("Pool simulation")
    theme.hero(
        "EMA 9/26 cross + RSI",
        "Buy every signal of <b>ema_rsi_cross</b> (daily EMA 9 crosses above EMA 26 while RSI "
        "&gt; 50) at its close, and sell when the day's high reaches the profit target. One "
        "shared pool of cash; open trades wait until they hit.",
    )
    sel = _universe(api)
    c1, c2, c3 = st.columns([2, 2, 3])
    capital = c1.number_input("Starting pool (₹)", 10_000.0, 1e10, 1_000_000.0, 100_000.0)
    start = c2.date_input("From", value=None, key="ps.start", help="Blank: all stored data.")
    targets = c3.multiselect("Profit targets (%)", TARGETS, TARGETS, key="ps.targets")
    sizing = st.radio("Available pool", list(SIZING), key="ps.sizing")

    if st.button("Run simulation", type="primary", disabled=not (sel and targets)):
        body: dict[str, Any] = {
            "universe": sel,
            "capital": capital,
            "targets": [float(t) for t in targets],
            "sizing": SIZING[sizing],
        }
        if start:
            body["start"] = start.isoformat() if isinstance(start, date) else str(start)
        try:
            with st.spinner("Simulating..."):
                st.session_state["ps.result"] = api.post("/pool-sim", body)
        except ApiError as exc:
            st.error(str(exc))
            return
    res = st.session_state.get("ps.result")
    if res:
        _show(res)


def _stored_daily(api: Any) -> list[str]:
    """NSE symbols that have stored daily bars."""
    rows = api.get("/data/status")["series"]
    return sorted(r["symbol"] for r in rows if r["timeframe"] == "1D" and r["exchange"] == "NSE")


WEAKEST = 9


def _weakest(stored: list[str]) -> list[str]:
    """The ``WEAKEST`` stored symbols with the lowest profit in the last run (best target)."""
    res = st.session_state.get("ps.result")
    if not res:
        return []
    best = max(res["results"], key=lambda r: r["summary"]["final_pool"])
    profit = {s: 0.0 for s in res["symbols"]}
    profit.update({e["symbol"]: e["profit"] for e in best["by_symbol"]})
    ranked = sorted((s for s in stored if s in profit), key=lambda s: profit[s])
    return ranked[:WEAKEST]


def _exclusion_picker(stored: list[str]) -> dict[str, Any]:
    """Click an ETF to exclude it; one button drops the weakest nine, one restores all."""
    key = "ps.excluded"
    st.session_state.setdefault(key, [])
    st.session_state[key] = [s for s in st.session_state[key] if s in stored]
    weak = _weakest(stored)
    theme.section("Exclude ETFs from the simulation")
    b1, b2, _ = st.columns([5, 3, 2])
    b1.button(
        f"Reset: drop the {WEAKEST} weakest ETFs",
        disabled=not weak,
        help="Ranked by profit in the last run; run once with all ETFs first.",
        on_click=lambda: st.session_state.update({key: weak}),
    )
    b2.button("Include all ETFs", on_click=lambda: st.session_state.update({key: []}))
    excluded = (
        st.pills(
            "ETFs (click to exclude)",
            stored,
            selection_mode="multi",
            key=key,
            label_visibility="collapsed",
        )
        or []
    )
    kept = [s for s in stored if s not in excluded]
    msg = f"Excluded: {', '.join(excluded) if excluded else 'none'}"
    res = st.session_state.get("ps.result")
    if res:
        ledger = res["results"][0]["ledger"]
        left = sum(1 for r in ledger if r["symbol"] not in excluded)
        msg += f" · {left} signals left"
    st.caption(f"{msg} · {len(kept)} of {len(stored)} ETFs in the simulation.")
    if not kept:
        st.error("Every ETF is excluded.")
    return {"symbols": kept} if kept else {}


def _universe(api: Any) -> dict[str, Any]:
    """Symbols to simulate: those with stored daily data, or any universe from the pickers."""
    source = st.radio(
        "Symbols from",
        ["Stored daily data", "Index / industry / sector / list"],
        horizontal=True,
        key="ps.source",
    )
    if source == "Stored daily data":
        stored = _stored_daily(api)
        if not stored:
            st.error("No daily data stored yet. Fetch some on the Data page.")
            return {}
        return _exclusion_picker(stored)
    sel = universe_picker(api, "ps", default_mode="Index")
    if not sel:
        return {}
    try:
        items = api.post("/universes/resolve", sel, timeframes=["1D"])["items"]
    except ApiError as exc:
        st.warning(str(exc))
        return {}
    ready = [i for i in items if i["data"].get("1D", 0) > 0]
    (st.success if ready else st.error)(
        f"**{len(items)}** symbols selected, **{len(ready)}** with stored daily data."
        + ("" if ready else " Fetch them on the Data page, or switch to *Stored daily data*.")
    )
    return sel if ready else {}


def _pct(value: float | None, digits: int = 1) -> str:
    """Signed percent with an arrow, e.g. ``▲ +12.3%`` (colour is never the only cue)."""
    if value is None:
        return "-"
    return theme.arrow(f"{value:+,.{digits}f}%", value)


def _show(res: dict[str, Any]) -> None:
    results = res["results"]
    capital = res["capital"]
    syms = res["symbols"]
    theme.section("Results by profit target")
    st.caption(f"{len(syms)} symbols: {', '.join(syms[:10])}" + (" ..." if len(syms) > 10 else ""))
    if res["missing"]:
        st.warning(f"No stored daily data (skipped): {', '.join(res['missing'])}")

    best = max(results, key=lambda r: r["summary"]["final_pool"])
    theme.cards(
        [
            {
                "title": f"+{r['target_pct']:g}% target",
                "value": inr(r["summary"]["final_pool"]),
                "tone": theme.sign_class(r["summary"]["total_return_pct"]),
                "color": POOL_COLORS[i % len(POOL_COLORS)],
                "lines": [
                    f'Return <span class="{theme.sign_class(r["summary"]["total_return_pct"])}">'
                    f"{_pct(r['summary']['total_return_pct'])}</span>"
                    f" · CAGR <b>{_pct(r['summary']['cagr_pct'])}</b>"
                    + ('<span class="bl-badge">best</span>' if r is best else ""),
                    f"<b>{r['summary']['trades']}</b> trades · "
                    f"<b>{r['summary']['skipped']}</b> skipped · "
                    f"<b>{r['summary']['open']}</b> open",
                    f"Avg <b>{fmt(r['summary']['avg_days_held'], 1)}d</b> held · max "
                    f"<b>{fmt(r['summary']['max_days_held'])}d</b>",
                    "Max drawdown "
                    f'<span class="neg">{_pct(r["summary"]["max_drawdown_pct"])}</span>',
                ],
            }
            for i, r in enumerate(results)
        ]
    )
    theme.table(
        [
            "Target",
            "Signals",
            "Taken",
            "Skipped (no cash)",
            "Open",
            "Final pool",
            "Return",
            "CAGR",
            "Avg days",
            "Max days",
            "Max drawdown",
        ],
        [
            [
                (f"+{r['target_pct']:g}%", "pos"),
                (r["summary"]["signals"], ""),
                (r["summary"]["trades"], ""),
                (r["summary"]["skipped"], "dim"),
                (r["summary"]["open"], "dim"),
                (
                    inr(r["summary"]["final_pool"]),
                    theme.sign_class(r["summary"]["total_return_pct"]),
                ),
                (
                    _pct(r["summary"]["total_return_pct"]),
                    theme.sign_class(r["summary"]["total_return_pct"]),
                ),
                (_pct(r["summary"]["cagr_pct"]), theme.sign_class(r["summary"]["cagr_pct"])),
                (fmt(r["summary"]["avg_days_held"], 1), ""),
                (fmt(r["summary"]["max_days_held"]), ""),
                (_pct(r["summary"]["max_drawdown_pct"]), "neg"),
            ]
            for r in results
        ],
    )
    st.markdown(
        '<div class="bl-note">Final pool = capital + realised profit; open trades are carried at '
        "cost. Entries at the signal close, targets fill exactly at the level, no costs or "
        "slippage.</div>",
        unsafe_allow_html=True,
    )
    theme.section("Pool value over time")
    st.plotly_chart(pool_curves_fig(results, capital), use_container_width=True)
    st.markdown(
        '<div class="bl-note">The chart values the pool every day with open trades marked at '
        "their latest close, so its end values can sit below the final pool above, which carries "
        "open trades at cost.</div>",
        unsafe_allow_html=True,
    )

    theme.section("Details")
    pick = st.radio(
        "Target",
        [r["target_pct"] for r in results],
        format_func=lambda t: f"+{t:g}%",
        horizontal=True,
        key="ps.pick",
    )
    idx = next(i for i, r in enumerate(results) if r["target_pct"] == pick)
    one = results[idx]
    color = POOL_COLORS[idx % len(POOL_COLORS)]
    a, b = st.columns(2)
    with a:
        theme.section("By year")
        theme.table(
            ["Year", "Signals", "Taken", "Skipped", "Profit"],
            [
                [
                    str(y["year"]),
                    y["signals"],
                    y["taken"],
                    (y["skipped"], "dim"),
                    (theme.arrow(inr(y["profit"]), y["profit"]), theme.sign_class(y["profit"])),
                ]
                for y in one["by_year"]
            ],
        )
        st.markdown(
            '<div class="bl-note">Profit counts in the year a trade exits.</div>',
            unsafe_allow_html=True,
        )
    with b:
        theme.section("Profit by symbol")
        st.plotly_chart(profit_bars_fig(one["by_symbol"], color), use_container_width=True)

    if one["ledger"]:
        theme.section("Trade ledger")
        theme.table(
            ["Date", "Symbol", "Buy", "Invested", "Status", "Exit", "Days", "Sell value", "Profit"],
            [
                [
                    r["date"],
                    (r["symbol"], "pos"),
                    f"{r['buy_price']:,.2f}",
                    (f"{r['invested']:,.0f}" if r.get("invested") else "-", ""),
                    (theme.chip(r["status"]), "raw"),
                    (r.get("exit_date") or "-", "dim"),
                    (r.get("days_held") if r.get("days_held") is not None else "-", "dim"),
                    (f"{r['sell_value']:,.0f}" if r.get("sell_value") else "-", ""),
                    (
                        theme.arrow(f"{r['profit']:+,.0f}", r["profit"])
                        if r.get("profit") is not None
                        else "-",
                        theme.sign_class(r.get("profit")),
                    ),
                ]
                for r in one["ledger"]
            ],
            height=480,
        )
        import pandas as pd

        st.download_button(
            "Download ledger CSV",
            pd.DataFrame(one["ledger"]).to_csv(index=False),
            f"pool-ledger-{pick:g}pct.csv",
            "text/csv",
        )
