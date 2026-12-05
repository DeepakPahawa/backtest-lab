"""Pattern explorer: scan a universe, see detected patterns and their historical success rate."""

from __future__ import annotations

import pandas as pd
import plotly.express as px
import streamlit as st

from backtestlab.dashboard.charts import SUCCESS, pattern_fig
from backtestlab.dashboard.client import ApiClient, ApiError
from backtestlab.dashboard.forms import run_job, universe_picker
from backtestlab.dashboard.state import get_api, plugins

NOTE = (
    "A pattern **succeeds** when price reaches its measured target before touching its "
    "invalidation level within the horizon (default 20 bars)."
)


def render() -> None:
    api = get_api()
    st.title("Pattern explorer")
    st.caption(NOTE)
    scan_tab, stats_tab, found_tab = st.tabs(["Scan", "Success rates", "Detections"])
    with scan_tab:
        _scan(api)
    with stats_tab:
        _stats(api)
    with found_tab:
        _detections(api)


def _scan(api: ApiClient) -> None:
    detectors = plugins(api.base_url)["patterns"]
    sel = universe_picker(api, "pat", default_mode="Industry")
    c1, c2, c3, c4 = st.columns([1, 1, 1, 2])
    tf = c1.selectbox("Timeframe", ["1D", "4H", "1H", "1W", "1M"], key="pat.tf")
    kind = c2.selectbox("Kind", ["chart", "candlestick", "all"], key="pat.kind")
    since = c3.date_input("Since", value=None, key="pat.since")
    names = sorted(d["name"] for d in detectors if kind == "all" or d["pattern_kind"] == kind)
    picked = c4.multiselect(
        "Only these detectors (blank = all of the kind)", names, key="pat.names"
    )
    horizon = st.slider("Outcome horizon (bars)", 5, 100, 20, key="pat.h")
    if st.button("Scan", type="primary", disabled=not sel):
        body = {
            "universe": sel,
            "timeframe": tf,
            "kind": kind,
            "patterns": picked,
            "horizon": horizon,
        }
        if since:
            body["since"] = since.isoformat()
        try:
            job = api.post("/patterns/scan", body)
        except ApiError as exc:
            st.error(str(exc))
            return
        done = run_job(api, job, "Scan")
        if done:
            r = done["result"]
            st.success(f"{r['count']:,} patterns on {r['symbols_scanned']} symbols (saved).")
            if r["missing_data"]:
                st.caption(f"No {tf} data for: {', '.join(r['missing_data'][:20])}")


def _stats(api: ApiClient) -> None:
    c1, c2, c3 = st.columns(3)
    by = c1.multiselect(
        "Group by",
        ["pattern", "timeframe", "industry", "sector", "direction", "symbol"],
        ["pattern", "timeframe"],
        key="ps.by",
    )
    tf = c2.selectbox("Timeframe", ["(all)", "1D", "4H", "1H", "1W", "1M"], key="ps.tf")
    min_n = c3.number_input("Min detections", 1, 1000, 5, key="ps.min")
    if not by:
        return
    rows = api.get(
        "/patterns/stats", by=by, timeframe=None if tf == "(all)" else tf, min_count=int(min_n)
    )
    if not rows:
        st.info("No stored patterns match. Scan on the first tab.")
        return
    df = pd.DataFrame(rows)
    df["success_pct"] = df["success_rate"] * 100
    df["label"] = df[by].astype(str).agg(" · ".join, axis=1)
    top = df.sort_values("success_pct", ascending=True).tail(25)
    fig = px.bar(
        top,
        x="success_pct",
        y="label",
        orientation="h",
        text="n",
        color_discrete_sequence=[SUCCESS],
        labels={"success_pct": "Success rate %", "label": ""},
    )
    fig.update_traces(texttemplate="n=%{text}", textposition="outside")
    fig.update_layout(height=max(300, 26 * len(top) + 120), xaxis_range=[0, 100], margin={"t": 20})
    st.plotly_chart(fig, use_container_width=True)
    st.dataframe(
        df.drop(columns=["label"]).sort_values("success_pct", ascending=False),
        use_container_width=True,
        hide_index=True,
        column_config={
            "success_pct": st.column_config.ProgressColumn(
                "success %", min_value=0, max_value=100, format="%.1f"
            )
        },
    )


def _detections(api: ApiClient) -> None:
    c1, c2, c3 = st.columns(3)
    tf = c1.selectbox("Timeframe", ["(all)", "1D", "4H", "1H", "1W", "1M"], key="pd.tf")
    sym = c2.text_input("Symbol", key="pd.sym")
    outcome = c3.multiselect("Outcome", ["success", "failure", "expired", "open"], key="pd.out")
    rows = api.get(
        "/patterns",
        timeframe=None if tf == "(all)" else tf,
        symbol=[sym.upper()] if sym else None,
        limit=2000,
    )
    if not rows:
        st.info("No stored detections.")
        return
    df = pd.DataFrame(rows)
    if outcome:
        df = df[df["outcome"].isin(outcome)]
    df = df.sort_values("confirmed_at", ascending=False)
    shown = df[
        [
            "id",
            "confirmed_at",
            "symbol",
            "timeframe",
            "pattern",
            "bias",
            "confidence",
            "outcome",
            "level",
            "target",
            "invalidation",
        ]
    ]
    event = st.dataframe(
        shown,
        use_container_width=True,
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        height=320,
    )
    sel = event.selection.rows
    if sel:
        pid = int(shown.iloc[sel[0]]["id"])
        try:
            st.plotly_chart(pattern_fig(api.get(f"/patterns/{pid}")), use_container_width=True)
        except ApiError as exc:
            st.error(str(exc))
    else:
        st.caption("Select a row to see the pattern on its chart.")
