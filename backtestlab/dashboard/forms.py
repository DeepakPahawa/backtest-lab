"""Reusable Streamlit widgets: schema-driven parameter forms, universe and timeframe pickers."""

from __future__ import annotations

import json
from typing import Any

import streamlit as st

from backtestlab.dashboard.client import ApiClient, ApiError

TIMEFRAMES = ["1H", "4H", "1D", "1W", "1M"]


def _kind(prop: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """(json type, the property to read limits from), seeing through ``X | None``."""
    options = [o for o in prop.get("anyOf", []) if o.get("type") != "null"]
    if options:
        prop = {**{k: v for k, v in prop.items() if k != "anyOf"}, **options[0]}
    if "enum" in prop:
        return "enum", prop
    return str(prop.get("type", "string")), prop


def param_form(
    schema: dict[str, Any],
    key: str,
    *,
    columns: int = 3,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Widgets for every property of a plugin's JSON schema; returns ``{name: value}``.

    Numbers use the declared min / max and the optimisation step; enums are selectboxes;
    anything structured is a JSON text box.
    """
    props: dict[str, Any] = schema.get("properties", {})
    values: dict[str, Any] = {}
    cols = st.columns(columns) if props else []
    for n, (name, prop) in enumerate(props.items()):
        kind, p = _kind(prop)
        default = (overrides or {}).get(name, prop.get("default"))
        label = prop.get("title", name).replace("_", " ")
        help_ = prop.get("description")
        wkey = f"{key}.{name}"
        with cols[n % columns]:
            if kind == "boolean":
                values[name] = st.checkbox(label, bool(default), help=help_, key=wkey)
            elif kind == "enum":
                options = list(p["enum"])
                idx = options.index(default) if default in options else 0
                values[name] = st.selectbox(label, options, idx, help=help_, key=wkey)
            elif kind in ("integer", "number"):
                values[name] = _number(label, kind, p, default, help_, wkey)
            elif kind == "string":
                values[name] = st.text_input(label, str(default or ""), help=help_, key=wkey)
            else:
                text = st.text_input(
                    label, json.dumps(default) if default is not None else "", help=help_, key=wkey
                )
                try:
                    values[name] = json.loads(text) if text.strip() else None
                except ValueError:
                    st.caption(":red[not valid JSON]")
                    values[name] = default
    return values


def _number(  # noqa: PLR0917
    label: str, kind: str, p: dict[str, Any], default: Any, help_: str | None, key: str
) -> Any:
    lo, hi = (
        p.get("minimum", p.get("exclusiveMinimum")),
        p.get("maximum", p.get("exclusiveMaximum")),
    )
    step = (p.get("optimize") or {}).get("step")
    is_int = kind == "integer"
    cast = int if is_int else float
    kwargs: dict[str, Any] = {"help": help_, "key": key}
    if lo is not None:
        kwargs["min_value"] = cast(lo)
    if hi is not None:
        kwargs["max_value"] = cast(hi)
    kwargs["step"] = cast(step) if step else (1 if is_int else 0.1)
    start = cast(default) if default is not None else cast(lo if lo is not None else 0)
    if "min_value" in kwargs:
        start = max(start, kwargs["min_value"])
    return st.number_input(label, value=start, **kwargs)


def changed(values: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """Only the params that differ from their defaults (a smaller, clearer request)."""
    props = schema.get("properties", {})
    return {k: v for k, v in values.items() if v != props.get(k, {}).get("default")}


def timeframes_picker(key: str, default: list[str] | None = None) -> list[str]:
    return st.multiselect(
        "Timeframes",
        TIMEFRAMES,
        default or ["1D"],
        key=key,
        help="One backtest per timeframe. 4H is built from 1H bars, 1W / 1M from daily bars.",
    )


@st.cache_data(ttl=60, show_spinner=False)
def _catalog(url: str) -> dict[str, Any]:
    api = ApiClient(url)
    out: dict[str, Any] = {"industries": [], "indices": [], "universes": [], "sectors": []}
    for name, path, extra in (
        ("industries", "/industries", {}),
        ("indices", "/indices", {}),
        ("universes", "/universes", {}),
        ("sectors", "/industries", {"level": "sector"}),
    ):
        try:
            out[name] = api.get(path, **extra)
        except ApiError:
            out[name] = []
    return out


MODES = ["Industry", "Index", "Sector", "Named list", "Symbols", "F&O segment"]


def universe_picker(api: ApiClient, key: str, *, default_mode: str = "Industry") -> dict[str, Any]:
    """Pick what to trade: an industry, index, sector, named list, symbols or an F&O segment.

    Returns a ``UniverseSelector`` dict for the API.
    """
    cat = _catalog(api.base_url)
    mode = st.radio(
        "Universe",
        MODES,
        index=MODES.index(default_mode),
        horizontal=True,
        key=f"{key}.mode",
        help="Stock = Symbols. Industry / Index / Sector select members from the NSE snapshots.",
    )
    sel: dict[str, Any] = {}
    if mode == "Industry":
        names = [i["name"] for i in cat["industries"]]
        default = ["Information Technology"] if "Information Technology" in names else names[:1]
        picked = st.multiselect(
            "Industries",
            names,
            default,
            key=f"{key}.ind",
            format_func=lambda n: (
                f"{n} ({next(i['stocks'] for i in cat['industries'] if i['name'] == n)})"
            ),
        )
        sel["industries"] = picked
        index = st.selectbox(
            "Limit to an index (optional)",
            ["(any)", *[i["index_name"] for i in cat["indices"]]],
            key=f"{key}.ind_idx",
        )
        if index != "(any)":
            sel["indices"] = [index]
    elif mode == "Index":
        names = [i["index_name"] for i in cat["indices"]]
        sel["indices"] = st.multiselect(
            "Indices", names, names[:1] if names else [], key=f"{key}.idx"
        )
    elif mode == "Sector":
        sel["sectors"] = st.multiselect(
            "Sectors", [i["name"] for i in cat["sectors"]], key=f"{key}.sec"
        )
    elif mode == "Named list":
        names = [u["name"] for u in cat["universes"]]
        sel["name"] = st.selectbox("List", names, key=f"{key}.name") if names else None
    elif mode == "Symbols":
        text = st.text_input("Symbols (comma separated)", "RELIANCE, TCS", key=f"{key}.syms")
        sel["symbols"] = [s.strip().upper() for s in text.split(",") if s.strip()]
    else:
        seg = st.radio("Segment", ["FUTURES", "OPTIONS"], horizontal=True, key=f"{key}.seg")
        sel["segment"] = seg
        sel["indices"] = st.multiselect(
            "Underlyings from index (optional)",
            [i["index_name"] for i in cat["indices"]],
            key=f"{key}.fno_idx",
        )
        text = st.text_input("Underlying symbols (optional)", "", key=f"{key}.fno_syms")
        sel["symbols"] = [s.strip().upper() for s in text.split(",") if s.strip()]
    with st.expander("Exclude / limit", expanded=False):
        ex = st.text_input("Exclude symbols", "", key=f"{key}.ex")
        sel["exclude"] = [s.strip().upper() for s in ex.split(",") if s.strip()]
        cap = st.number_input("Max symbols (0 = all)", 0, 2000, 0, key=f"{key}.cap")
        if cap:
            sel["max_symbols"] = int(cap)
    return {k: v for k, v in sel.items() if v not in (None, [], "")}


def universe_label(sel: dict[str, Any]) -> str:
    parts = [
        *sel.get("industries", []),
        *sel.get("indices", []),
        *sel.get("sectors", []),
        *([sel["name"]] if sel.get("name") else []),
        *sel.get("symbols", []),
    ]
    return ", ".join(parts) or sel.get("segment", "?")


def run_job(api: ApiClient, job: dict[str, Any], label: str) -> dict[str, Any] | None:
    """Show a job's progress until it ends; returns the finished job or ``None`` on failure."""
    bar = st.progress(0.0, text=f"{label}: queued")

    def show(state: dict[str, Any]) -> None:
        p = state.get("progress") or {}
        total = p.get("total") or 0
        frac = (p.get("done", 0) / total) if total else 0.0
        bar.progress(
            min(1.0, frac), text=f"{label}: {state['status'].lower()} {p.get('message', '')}"
        )

    try:
        done = api.wait(job, show)
    except ApiError as exc:
        bar.empty()
        st.error(str(exc))
        return None
    bar.progress(1.0, text=f"{label}: done")
    return done
