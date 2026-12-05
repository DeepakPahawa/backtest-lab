"""Data page: Kite login, fetch / update candles, stored series, data quality."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from backtestlab.dashboard.client import ApiClient, ApiError
from backtestlab.dashboard.forms import run_job, timeframes_picker, universe_label, universe_picker
from backtestlab.dashboard.state import get_api


def render() -> None:
    api = get_api()
    st.title("Data")
    status = api.get("/data/status")
    _kite_panel(api, status["kite"])
    st.divider()
    _fetch_panel(api, status)
    st.divider()
    _stored_panel(status)
    st.divider()
    _quality_panel(api, status)


def _kite_panel(api: ApiClient, kite: dict[str, Any]) -> None:
    st.subheader("Kite session")
    left, right = st.columns([2, 3])
    with left:
        if kite["logged_in"]:
            st.success(f"Logged in as **{kite['user_id']}** until {kite['expires_at'][:16]} IST")
            if st.button("Log out"):
                api.post("/kite/logout")
                st.rerun()
        elif not kite["configured"]:
            st.warning(kite["message"] or "Kite is not configured.")
            st.caption("Add KITE_API_KEY and KITE_API_SECRET to `.env`, then restart the API.")
        else:
            st.warning(kite["message"] or "Not logged in.")
    with right:
        if kite["configured"] and not kite["logged_in"]:
            try:
                url = api.get("/kite/login-url")["url"]
            except ApiError as exc:
                st.error(str(exc))
                return
            st.link_button("1. Open Kite login", url)
            st.caption(
                "After signing in Kite redirects to your app's redirect URL. If that is "
                "`<api>/kite/callback` you are done; otherwise paste the redirected URL or its "
                "`request_token` here."
            )
            pasted = st.text_input("2. Paste the redirected URL or request_token", type="password")
            if st.button("Complete login", disabled=not pasted):
                try:
                    api.post("/kite/session", {"token_or_url": pasted})
                    st.rerun()
                except ApiError as exc:
                    st.error(str(exc))


def _fetch_panel(api: ApiClient, status: dict[str, Any]) -> None:
    st.subheader("Fetch & update")
    kite_ok = status["kite"]["logged_in"]
    master = status["instrument_master"]
    c1, c2 = st.columns([3, 2])
    with c2:
        st.caption(
            "Instrument master: "
            + (", ".join(f"{k} {v}" for k, v in master.items()) if master else "not synced")
        )
        if st.button("Sync instrument master", disabled=not kite_ok):
            job = api.post("/data/instruments/sync")
            if run_job(api, job, "Sync instruments"):
                st.rerun()
        if st.button("Update all stored data to now", disabled=not kite_ok):
            job = api.post("/data/fetch", {"update": True, "timeframes": []})
            done = run_job(api, job, "Update")
            if done:
                _show_fetch_result(done["result"])
    with c1:
        sel = universe_picker(api, "fetch", default_mode="Symbols")
        tfs = timeframes_picker("fetch.tfs", ["1D"])
        a, b, c = st.columns(3)
        start = a.date_input("From (blank = default lookback)", value=None, key="fetch.start")
        end = b.date_input("To", value=None, key="fetch.end")
        force = c.checkbox("Force refetch", help="Refetch even where data is already stored.")
        if st.button(
            f"Fetch {universe_label(sel)}", type="primary", disabled=not (kite_ok and sel and tfs)
        ):
            body = {"universe": sel, "timeframes": tfs, "force": force}
            if start:
                body["start"] = start.isoformat()
            if end:
                body["end"] = end.isoformat()
            try:
                job = api.post("/data/fetch", body)
            except ApiError as exc:
                st.error(str(exc))
            else:
                done = run_job(api, job, "Fetch")
                if done:
                    _show_fetch_result(done["result"])
    if not kite_ok:
        st.info("Log in to Kite to fetch or update data. Backtests on stored data work without it.")


def _show_fetch_result(res: dict[str, Any]) -> None:
    if res["failed"]:
        st.warning(f"{res['done']} task(s) ok, {res['failed']} failed. {res['message']}")
        st.code("\n".join(res["errors"]))
    else:
        st.success(
            f"{res['message'] if res['tasks'] == 0 else ''} {res['rows']:,} bars written "
            f"in {res['done']} task(s)."
        )


def _stored_panel(status: dict[str, Any]) -> None:
    st.subheader(f"Stored series ({status['series_count']})")
    if not status["series"]:
        st.info("Nothing stored yet. Fetch some symbols above.")
        return
    df = pd.DataFrame(status["series"])
    c1, c2 = st.columns(2)
    tfs = c1.multiselect("Timeframe", sorted(df["timeframe"].unique()), key="stored.tf")
    q = c2.text_input("Symbol contains", key="stored.q")
    if tfs:
        df = df[df["timeframe"].isin(tfs)]
    if q:
        df = df[df["symbol"].str.contains(q, case=False)]
    show = df[["symbol", "exchange", "segment", "timeframe", "rows", "first", "last", "source"]]
    st.dataframe(show, use_container_width=True, hide_index=True)
    jobs = status["fetch_jobs"]
    if jobs:
        with st.expander("Recent fetch jobs"):
            st.dataframe(pd.DataFrame(jobs), use_container_width=True, hide_index=True)


def _quality_panel(api: ApiClient, status: dict[str, Any]) -> None:
    st.subheader("Data quality")
    symbols = sorted({s["symbol"] for s in status["series"]})
    if not symbols:
        return
    c1, c2 = st.columns([3, 1])
    picked = c1.multiselect("Symbols (blank = all stored)", symbols, key="dq.syms")
    tf = c2.selectbox("Timeframe", ["(all)", "1H", "1D"], key="dq.tf")
    if st.button("Run quality checks"):
        rep = api.get(
            "/data/quality", symbol=picked or None, timeframe=None if tf == "(all)" else tf
        )
        a, b, c = st.columns(3)
        a.metric("Series checked", rep["series_checked"])
        b.metric("Errors", rep["errors"])
        c.metric("Warnings", rep["warnings"])
        if rep["issues"]:
            df = pd.DataFrame(rep["issues"])
            df["sample"] = df["sample"].map(", ".join)
            st.dataframe(
                df.sort_values(["severity", "key"]), use_container_width=True, hide_index=True
            )
        else:
            st.success("No issues found.")
