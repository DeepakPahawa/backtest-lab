"""Leaderboard page: strategy x industry x timeframe success-rate heatmap, plus experiment
leaderboards (in-sample vs out-of-sample with overfit warnings)."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from backtestlab.dashboard.charts import heatmap_fig
from backtestlab.dashboard.client import ApiClient
from backtestlab.dashboard.state import get_api


def render() -> None:
    api = get_api()
    st.title("Leaderboard")
    runs_tab, exp_tab = st.tabs(["Runs: success-rate heatmap", "Experiments: IS vs OOS"])
    with runs_tab:
        _runs(api)
    with exp_tab:
        _experiments(api)


def _runs(api: ApiClient) -> None:
    c1, c2, c3 = st.columns([2, 2, 1])
    min_trades = c3.number_input("Min trades per cell", 0, 1000, 10)
    latest = c3.checkbox("Latest run per config", True, help="Do not double count re-runs.")
    rows = api.get(
        "/leaderboard",
        group_by=["industry", "timeframe"],
        min_trades=int(min_trades),
        latest_only=latest,
    )
    if not rows:
        st.info("No completed runs with trades yet. Run a backtest first.")
        return
    df = pd.DataFrame(rows)
    strategies = c1.multiselect("Strategies", sorted(df["strategy"].unique()), key="lb.strat")
    timeframes = c2.multiselect("Timeframes", sorted(df["timeframe"].unique()), key="lb.tf")
    if strategies:
        df = df[df["strategy"].isin(strategies)]
    if timeframes:
        df = df[df["timeframe"].isin(timeframes)]
    if df.empty:
        st.info("Nothing matches those filters.")
        return
    df = df.assign(column=df["strategy"] + " · " + df["timeframe"])
    pivot = df.pivot_table(
        index="industry", columns="column", values="success_rate", aggfunc="first"
    )
    st.plotly_chart(
        heatmap_fig(pivot, title="Success rate % by industry (rows) and strategy · timeframe"),
        use_container_width=True,
    )
    st.caption(
        "Success rate = SUCCESS / (SUCCESS + FAILURE) under each run's outcome rule. "
        "Hover for values; blank cells have too few trades."
    )
    show = df[
        [
            "strategy",
            "industry",
            "timeframe",
            "trades",
            "success_rate",
            "success_rate_low",
            "success_rate_high",
            "expectancy",
            "profit_factor",
            "net_pnl",
            "confidence",
        ]
    ]
    st.dataframe(
        show.sort_values("success_rate", ascending=False),
        use_container_width=True,
        hide_index=True,
        column_config={
            "success_rate": st.column_config.ProgressColumn(
                "success %", min_value=0, max_value=100, format="%.1f"
            )
        },
    )


def _experiments(api: ApiClient) -> None:
    exps = api.get("/experiments")
    if not exps:
        st.info("No experiments yet. Submit a spec to `POST /experiments` (see /docs).")
        return
    pick = st.selectbox(
        "Experiment",
        exps,
        format_func=lambda e: f"{e['name']} · {e['status']} · {sum(e['jobs'].values())} jobs",
    )
    c1, c2 = st.columns(2)
    sort = c1.selectbox(
        "Rank by",
        [
            "oos_objective",
            "oos_expectancy",
            "oos_profit_factor",
            "oos_success_rate",
            "oos_net_pnl",
            "wfa_efficiency",
            "is_objective",
        ],
    )
    hide = c2.multiselect(
        "Hide verdicts",
        ["OVERFIT", "LOW SAMPLE", "NO TRADES", "CAUTION", "ROBUST"],
        default=["NO TRADES"],
    )
    board = api.get(f"/experiments/{pick['id']}/leaderboard", sort=sort, hide=hide, top=200)
    if not board:
        st.info("No finished jobs to rank.")
        return
    df = pd.DataFrame(board)
    cols = [
        "strategy",
        "universe",
        "timeframe",
        "params",
        "is_trades",
        "is_success_rate",
        "oos_trades",
        "oos_success_rate",
        "oos_expectancy",
        "success_drop",
        "verdict",
        "flags",
    ]
    df["flags"] = df["flags"].map(lambda f: ", ".join(f) if isinstance(f, list) else f)
    st.dataframe(
        df[[c for c in cols if c in df.columns]], use_container_width=True, hide_index=True
    )
