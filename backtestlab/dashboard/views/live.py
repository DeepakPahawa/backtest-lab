"""Live trading page: status, kill switch, arming, watchlist, a dry run, and the history of
signals, orders, positions (with their GTT targets) and the audit trail."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from backtestlab.dashboard import theme
from backtestlab.dashboard.client import ApiClient, ApiError
from backtestlab.dashboard.state import get_api, inr


def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        st.error(str(exc))
        return None


def render() -> None:
    theme.apply()
    api = get_api()
    st.title("Live trading")
    st_ = _call(api.get, "/live/status")
    if st_ is None:
        return
    mode = st_["mode"]
    theme.hero(
        f"{st_['strategy']} - {mode.upper()} mode",
        f"Every trading day at <b>{st_['eval_time']} IST</b> the strategy is checked on the "
        f"watchlist. A signal buys with at most <b>{st_['max_alloc_pct']:g}%</b> of available "
        f"cash and places a Kite GTT sell at <b>+{st_['target_pct']:g}%</b>. No stop-loss.",
    )
    kite = st_["kite"]
    theme.cards(
        [
            {"title": "Mode", "value": mode.upper(), "lines": [f"enabled: {st_['enabled']}"]},
            {
                "title": "Armed",
                "value": "YES" if st_["armed"] else "no",
                "tone": "pos" if st_["armed"] else "",
            },
            {
                "title": "Kill switch",
                "value": "ON" if st_["kill_switch"] else "off",
                "tone": "neg" if st_["kill_switch"] else "",
            },
            {
                "title": "Kite",
                "value": kite["status"].replace("_", " "),
                "tone": "pos" if kite["logged_in"] else "neg",
            },
            {"title": "Open positions", "value": st_["open_positions"]},
            *(
                [{"title": "Paper cash", "value": inr(st_["paper_cash"])}]
                if "paper_cash" in st_
                else []
            ),
        ]
    )
    _controls(api, st_)
    _history(api)


def _controls(api: ApiClient, st_: dict[str, Any]) -> None:
    theme.section("Controls")
    c1, c2, c3 = st.columns(3)
    with c1:
        if st_["kill_switch"]:
            if st.button("Turn kill switch OFF"):
                _call(api.post, "/live/kill", {"on": False}) and st.rerun()
        elif st.button("KILL SWITCH: stop new buys", type="primary"):
            _call(api.post, "/live/kill", {"on": True, "reason": "dashboard"}) and st.rerun()
    with c2:
        if st_["armed"]:
            if st.button("Disarm"):
                _call(api.post, "/live/arm", {"on": False}) and st.rerun()
        else:
            confirm = st.text_input('Type "LIVE" to arm real orders', key="live.confirm")
            if st.button("Arm", disabled=confirm != "LIVE"):
                _call(api.post, "/live/arm", {"on": True, "confirm": confirm}) and st.rerun()
    with c3:
        if st.button("Dry run now", help="Evaluate and size today's signals; places nothing."):
            out = _call(api.post, "/live/run", {"dry_run": True})
            if out:
                st.dataframe(pd.DataFrame(out.get("results", [])), hide_index=True)

    text = st.text_input("Watchlist (comma separated)", ", ".join(st_["watchlist"]))
    if st.button("Save watchlist"):
        symbols = [s.strip() for s in text.split(",") if s.strip()]
        _call(api.put, "/live/watchlist", {"symbols": symbols}) and st.rerun()


def _history(api: ApiClient) -> None:
    tabs = st.tabs(["Signals", "Orders", "Positions", "Audit"])
    for tab, path in zip(
        tabs, ["/live/signals", "/live/orders", "/live/positions", "/live/audit"], strict=True
    ):
        with tab:
            rows = _call(api.get, path)
            if rows:
                st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
            elif rows is not None:
                st.caption("Nothing yet.")
