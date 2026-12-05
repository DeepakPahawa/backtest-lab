"""Backtest page: pick a strategy (auto-generated parameter form), universe, timeframes, costs
and sizing, run it as a background job and jump to the results."""

from __future__ import annotations

from datetime import date
from typing import Any

import streamlit as st

from backtestlab.dashboard import nav
from backtestlab.dashboard.client import ApiClient, ApiError
from backtestlab.dashboard.forms import (
    changed,
    param_form,
    run_job,
    timeframes_picker,
    universe_label,
    universe_picker,
)
from backtestlab.dashboard.state import by_name, count, fmt, get_api, inr, plugins

DEFAULT_STRATEGY = "rsi_mean_reversion"


def render() -> None:
    api = get_api()
    cat = plugins(api.base_url)
    strategies = by_name(cat["strategies"])
    st.title("Backtest")
    if not strategies:
        st.error("The API reports no strategies.")
        return

    names = sorted(strategies)
    name = st.selectbox(
        "Strategy",
        names,
        index=names.index(DEFAULT_STRATEGY) if DEFAULT_STRATEGY in names else 0,
        format_func=lambda n: n.replace("_", " ").title(),
    )
    strat = strategies[name]
    st.caption(strat["summary"])
    meta = []
    if strat.get("timeframe"):
        meta.append(f"fixed timeframe **{strat['timeframe']}**")
    if strat.get("confirm_timeframes"):
        meta.append("confirms on " + ", ".join(strat["confirm_timeframes"]))
    if strat.get("execution"):
        meta.append(f"trades via {strat['execution']}")
    if meta:
        st.caption(" · ".join(meta))
    with st.expander("Strategy parameters", expanded=True):
        params = param_form(strat["params_schema"], f"p.{name}")
    sel = universe_picker(api, "bt")

    c1, c2 = st.columns([2, 3])
    with c1:
        tfs = timeframes_picker("bt.tfs", ["4H"])
        if strat.get("timeframe") and tfs:
            st.caption(f"{name} runs on {strat['timeframe']}; extra timeframes are ignored.")
    with c2:
        d1, d2 = st.columns(2)
        start = d1.date_input("From", value=date(2022, 1, 1), key="bt.start")
        end = d2.date_input("To", value=None, key="bt.end", help="Blank: all stored data.")

    with st.expander("Costs, slippage, sizing and outcome rule"):
        costs, sizing, outcome, capital = _engine_options(cat)

    preview = _preview(api, sel, tfs)
    body: dict[str, Any] = {
        "strategy": name,
        "params": changed(params, strat["params_schema"]),
        "universe": sel,
        "timeframes": tfs,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "capital": capital,
        "costs": costs,
        "sizing": sizing,
        "outcome": outcome,
    }
    body = {k: v for k, v in body.items() if v is not None}
    runnable = bool(sel and tfs and preview != 0)
    if st.button(
        f"Run {name.replace('_', ' ')} on {universe_label(sel)} · {', '.join(tfs)}",
        type="primary",
        disabled=not runnable,
    ):
        _run(api, body)
    _last_runs()


def _engine_options(
    cat: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], float]:
    a, b = st.columns(2)
    capital = a.number_input("Initial capital (₹)", 10_000.0, 1e10, 1_000_000.0, 50_000.0)
    mode = b.selectbox(
        "Mode",
        ["isolated", "portfolio"],
        help="Isolated: each symbol trades its own capital. Portfolio: one shared account.",
    )
    max_pos = None
    if mode == "portfolio":
        max_pos = int(b.number_input("Max open positions", 1, 500, 10))

    cost_models = by_name(cat["cost_models"])
    slip_models = by_name(cat["slippage_models"])
    sizers = by_name(cat["sizers"])
    classifiers = by_name(cat["outcome_classifiers"])

    st.markdown("**Costs & slippage**")
    c1, c2 = st.columns(2)
    cost_model = c1.selectbox(
        "Cost model", sorted(cost_models), sorted(cost_models).index("zerodha")
    )
    slip = c2.selectbox("Slippage", sorted(slip_models), sorted(slip_models).index("none"))
    slip_params = param_form(slip_models[slip]["params_schema"], f"slip.{slip}", columns=3)

    st.markdown("**Position sizing**")
    sizer_name = st.selectbox("Sizer", ["(default: 100% of equity)", *sorted(sizers)])
    sizer_params: dict[str, Any] = {}
    if sizer_name in sizers:
        sizer_params = param_form(sizers[sizer_name]["params_schema"], f"sz.{sizer_name}")

    st.markdown("**What counts as a SUCCESS**")
    clf = st.selectbox("Outcome rule", sorted(classifiers), sorted(classifiers).index("net_pnl"))
    st.caption(classifiers[clf]["summary"])
    clf_params = param_form(classifiers[clf]["params_schema"], f"clf.{clf}")

    costs = {
        "cost_model": cost_model,
        "slippage_model": slip,
        "slippage_params": changed(slip_params, slip_models[slip]["params_schema"]),
    }
    sizing: dict[str, Any] = {"mode": mode, "sizer_params": sizer_params}
    if sizer_name in sizers:
        sizing["sizer"] = sizer_name
    if max_pos:
        sizing["max_positions"] = max_pos
    outcome = {"classifier": clf, "params": changed(clf_params, classifiers[clf]["params_schema"])}
    return costs, sizing, outcome, float(capital)


def _preview(api: ApiClient, sel: dict[str, Any], tfs: list[str]) -> int | None:
    """Resolve the universe and report how many symbols have stored data. ``None``: unknown."""
    if not sel or not tfs:
        return None
    try:
        res = api.post("/universes/resolve", sel, timeframes=tfs)
    except ApiError as exc:
        st.warning(str(exc))
        return None
    items = res["items"]
    ready = [i for i in items if all(i["data"].get(t, 0) > 0 for t in tfs)]
    msg = f"**{len(items)}** symbols selected, **{len(ready)}** with stored {'/'.join(tfs)} data."
    (st.success if ready else st.error)(msg)
    missing = [i["symbol"] for i in items if i not in ready]
    if missing:
        with st.expander(f"{len(missing)} without data (skipped, fetch them on the Data page)"):
            st.write(", ".join(missing))
    for note in res["notes"][:5]:
        st.caption(note)
    return len(ready)


def _run(api: ApiClient, body: dict[str, Any]) -> None:
    try:
        job = api.post("/backtests", body)
    except ApiError as exc:
        st.error(str(exc))
        return
    done = run_job(api, job, "Backtest")
    if not done:
        return
    res = done["result"]
    st.session_state["bt.last"] = res["runs"]
    for err in res["errors"]:
        st.warning(f"{err['timeframe']}: {err['error']}")
    if res["runs"]:
        st.session_state["results.run_id"] = res["runs"][0]["run_id"]


def _last_runs() -> None:
    runs = st.session_state.get("bt.last")
    if not runs:
        return
    st.subheader("Latest runs")
    for r in runs:
        c = st.columns(5)
        c[0].metric("Timeframe", r["timeframe"])
        c[1].metric("Success rate", fmt(r["success_rate"], 1, "%"))
        c[2].metric("Trades", count(r["trades"]))
        c[3].metric("Net P&L", inr(r["net_pnl"]))
        c[4].metric("Max drawdown", fmt(r["max_drawdown_pct"], 1, "%"))
        if r.get("skipped"):
            st.caption(
                f"{len(r['skipped'])} symbol(s) skipped (no data): {', '.join(r['skipped'][:10])}"
            )
        if st.button(f"Open {r['timeframe']} results", key=f"open.{r['run_id']}"):
            st.session_state["results.run_id"] = r["run_id"]
            st.switch_page(nav.PAGES["results"])
