"""Shared Streamlit state: the API client and cached catalogue lookups."""

from __future__ import annotations

from typing import Any

import streamlit as st

from backtestlab.dashboard.client import ApiClient


@st.cache_resource
def get_api() -> ApiClient:
    return ApiClient()


@st.cache_data(ttl=300, show_spinner=False)
def plugins(url: str) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = ApiClient(url).get("/plugins")
    return out


def by_name(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {i["name"]: i for i in items}


def fmt(value: Any, digits: int = 2, suffix: str = "") -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:,.{digits}f}{suffix}"
    return f"{value}{suffix}"


def inr(value: Any) -> str:
    """Rupees in lakh / crore for headline numbers (full figures stay in the tables)."""
    if value is None:
        return "-"
    v = float(value)
    sign = "-" if v < 0 else ""
    v = abs(v)
    if v >= 1e7:
        return f"{sign}₹{v / 1e7:,.2f} Cr"
    if v >= 1e5:
        return f"{sign}₹{v / 1e5:,.2f} L"
    return f"{sign}₹{v:,.0f}"


def count(value: Any) -> str:
    return "-" if value is None else f"{int(value):,}"
