"""Backtest Lab dashboard. Run with ``backtestlab dashboard serve`` (API must be running)."""

from __future__ import annotations

import streamlit as st

from backtestlab.dashboard import nav as nav_registry
from backtestlab.dashboard.client import ApiError
from backtestlab.dashboard.state import get_api
from backtestlab.dashboard.views import (
    backtest,
    btst,
    data,
    etf_topn,
    etf_trend_plan,
    leaderboard,
    live,
    patterns,
    pool_sim,
    results,
)


def main() -> None:
    st.set_page_config(page_title="Backtest Lab", page_icon="📈", layout="wide")
    api = get_api()
    pages = [
        st.Page(data.render, title="Data", icon="🗄️", url_path="data", default=True),
        st.Page(backtest.render, title="Backtest", icon="🧪", url_path="backtest"),
        st.Page(results.render, title="Results", icon="📊", url_path="results"),
        st.Page(leaderboard.render, title="Leaderboard", icon="🏆", url_path="leaderboard"),
        st.Page(patterns.render, title="Patterns", icon="🔎", url_path="patterns"),
        st.Page(pool_sim.render, title="Pool simulation", icon="💰", url_path="pool-sim"),
        st.Page(btst.render, title="BTST", icon="🌙", url_path="btst"),
        st.Page(etf_topn.render, title="ETF Top-N", icon="🏅", url_path="etf-topn"),
        st.Page(
            etf_trend_plan.render, title="ETF Trend Plan", icon="📈", url_path="etf-trend-plan"
        ),
        st.Page(live.render, title="Live trading", icon="🚦", url_path="live"),
    ]
    nav_registry.PAGES.update({p.url_path: p for p in pages})
    nav = st.navigation(pages)
    with st.sidebar:
        st.caption(f"API: {api.base_url}")
        try:
            health = api.get("/health")
            kite = api.get("/kite/status")
            st.success(f"API v{health['version']} connected", icon="✅")
            st.caption(
                "Kite: " + ("logged in" if kite["logged_in"] else kite["status"].replace("_", " "))
            )
        except ApiError as exc:
            st.error(str(exc))
            st.stop()
    nav.run()


main()
