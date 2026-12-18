"""A dark, colourful look for a dashboard page (slate surfaces, emerald / sky / amber / violet
accents, monospace numbers), matching the fii-tracker strategy page.

``apply()`` injects page-scoped CSS (it disappears when you leave the page); the helpers return
HTML strings for ``st.markdown(..., unsafe_allow_html=True)``. All text passed in is ours or the
API's numbers, never user HTML, but it is escaped anyway.
"""

# ruff: noqa: E501  (CSS lines)
from __future__ import annotations

from collections.abc import Sequence
from html import escape
from typing import Any

import streamlit as st

BG, SURFACE, SURFACE_2, BORDER = "#020617", "#0f172a", "#1e293b", "#334155"
TEXT, MUTED = "#e2e8f0", "#94a3b8"
EMERALD, SKY, AMBER, VIOLET, ROSE = "#34d399", "#38bdf8", "#fbbf24", "#a78bfa", "#fb7185"
ACCENTS = [EMERALD, SKY, AMBER, VIOLET]
SANS = 'ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'
MONO = 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace'

_CSS = f"""
<style>
[data-testid="stAppViewContainer"], [data-testid="stHeader"], .stApp {{ background: {BG}; }}
[data-testid="stSidebar"] {{ background: {SURFACE}; border-right: 1px solid {SURFACE_2}; }}
.stApp, .stApp p, .stApp label, .stApp span, .stApp li, .stApp h1, .stApp h2, .stApp h3,
.stApp div[data-testid="stMarkdownContainer"] {{ color: {TEXT}; font-family: {SANS}; }}
.stApp [data-testid="stCaptionContainer"], .stApp small {{ color: {MUTED}; }}
.stApp h1 {{ font-size: 1.9rem; letter-spacing: -0.02em; }}
.stApp h2, .stApp h3 {{ font-size: 1.15rem; margin-top: 1.4rem; }}
/* inputs */
.stApp [data-baseweb="input"], .stApp [data-baseweb="base-input"],
.stApp [data-baseweb="select"] > div, .stApp [data-baseweb="textarea"] {{
  background: {SURFACE} !important; border-color: {SURFACE_2} !important; border-radius: 10px; }}
.stApp input, .stApp textarea {{ color: {TEXT} !important; background: transparent !important; }}
.stApp [data-baseweb="tag"] {{ background: {EMERALD}22 !important; border: 1px solid {EMERALD}66;
  border-radius: 999px; }}
.stApp [data-baseweb="tag"] span {{ color: {EMERALD} !important; }}
.stApp [data-baseweb="popover"] *, .stApp [role="listbox"] {{ background: {SURFACE}; color: {TEXT}; }}
.stApp [data-testid="stExpander"] {{ background: {SURFACE}99; border: 1px solid {SURFACE_2};
  border-radius: 12px; }}
.stApp [data-testid="stExpander"] summary {{ color: {TEXT}; }}
/* radio as pills */
.stApp [role="radiogroup"] label {{ background: {SURFACE}; border: 1px solid {SURFACE_2};
  border-radius: 999px; padding: 6px 14px; margin-right: 6px; }}
.stApp [role="radiogroup"] label:has(input:checked) {{ background: {EMERALD}22;
  border-color: {EMERALD}; }}
/* buttons */
.stApp .stButton > button[kind="primary"], .stApp .stDownloadButton > button {{
  background: {EMERALD}; color: {BG}; border: 0; border-radius: 999px; font-weight: 700;
  padding: 0.5rem 1.6rem; }}
.stApp .stButton > button[kind="primary"]:hover {{ background: #6ee7b7; color: {BG}; }}
.stApp .stButton > button[kind="primary"]:disabled {{ background: {SURFACE_2}; color: {MUTED}; }}
.stApp [data-testid="stAlert"] {{ background: {SURFACE}; border: 1px solid {SURFACE_2};
  border-radius: 12px; }}
/* our blocks */
.bl-hero {{ background: linear-gradient(135deg, {SURFACE} 0%, #0b1a2e 100%);
  border: 1px solid {SURFACE_2}; border-radius: 16px; padding: 20px 24px; margin-bottom: 14px; }}
.bl-hero b {{ color: {EMERALD}; }}
.bl-hero p {{ color: {MUTED}; margin: 6px 0 0; line-height: 1.55; }}
.bl-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 14px; margin: 10px 0 18px; }}
.bl-card {{ background: {SURFACE}99; border: 1px solid {SURFACE_2}; border-top: 3px solid var(--c);
  border-radius: 14px; padding: 16px 18px; }}
.bl-card .t {{ color: var(--c); font-size: 13px; font-weight: 700; letter-spacing: .06em;
  text-transform: uppercase; }}
.bl-card .v {{ font-family: {MONO}; font-variant-numeric: tabular-nums; font-size: 28px; font-weight: 800; margin: 6px 0 2px; color: {TEXT}; }}
.bl-card .v.pos {{ color: {EMERALD}; }}
.bl-card .v.neg {{ color: {ROSE}; }}
.bl-card .s {{ color: {MUTED}; font-size: 12px; margin-top: 8px; line-height: 1.7; }}
.bl-card .s b {{ color: {TEXT}; font-weight: 600; }}
.bl-card .s .neg {{ color: {ROSE}; font-weight: 600; }}
.bl-card .s .pos {{ color: {EMERALD}; font-weight: 600; }}
.bl-badge {{ display: inline-block; background: {AMBER}22; color: {AMBER}; border: 1px solid {AMBER}55;
  border-radius: 999px; font-size: 11px; padding: 1px 9px; margin-left: 6px; }}
.bl-wrap {{ background: {SURFACE}99; border: 1px solid {SURFACE_2}; border-radius: 14px;
  overflow: auto; max-height: var(--h, none); margin: 6px 0 14px; }}
table.bl {{ width: 100%; border-collapse: collapse; font-size: 13px; font-family: {MONO};
  font-variant-numeric: tabular-nums; }}
table.bl th {{ position: sticky; top: 0; background: {SURFACE}; color: {MUTED}; font-weight: 600;
  text-align: right; padding: 10px 14px; border-bottom: 1px solid {SURFACE_2}; white-space: nowrap; }}
table.bl td {{ text-align: right; padding: 0 14px; height: 36px; border-bottom: 1px solid {SURFACE_2}66;
  white-space: nowrap; color: {TEXT}; }}
table.bl th:first-child, table.bl td:first-child {{ text-align: left; }}
table.bl tr:hover td {{ background: {SURFACE_2}55; }}
table.bl .pos {{ color: {EMERALD}; font-weight: 600; }}
table.bl .neg {{ color: {ROSE}; font-weight: 600; }}
table.bl .dim {{ color: {MUTED}; }}
.chip {{ display: inline-block; border-radius: 999px; padding: 1px 10px; font-size: 11px;
  font-weight: 700; border: 1px solid; }}
.chip.TARGET {{ color: {EMERALD}; background: {EMERALD}1a; border-color: {EMERALD}66; }}
.chip.OPEN {{ color: {AMBER}; background: {AMBER}1a; border-color: {AMBER}66; }}
.chip.WIN {{ color: {EMERALD}; background: {EMERALD}1a; border-color: {EMERALD}66; }}
.chip.LOSS {{ color: {ROSE}; background: {ROSE}1a; border-color: {ROSE}66; }}
.chip.SKIPPED {{ color: {MUTED}; background: {SURFACE_2}; border-color: {BORDER}; }}
.bl-sec {{ display: flex; align-items: center; gap: 10px; margin: 26px 0 6px; font-size: 1.1rem;
  font-weight: 700; }}
.bl-sec::before {{ content: ""; width: 6px; height: 22px; border-radius: 3px; background: {EMERALD}; }}
.bl-note {{ color: {MUTED}; font-size: 12px; margin: 4px 0 10px; }}
/* accessibility: 44px targets, visible focus, reduced motion */
.stApp .stButton > button, .stApp .stDownloadButton > button {{ min-height: 44px; }}
.stApp [role="radiogroup"] label {{ min-height: 44px; display: inline-flex; align-items: center; }}
.stApp [data-baseweb="input"], .stApp [data-baseweb="select"] > div {{ min-height: 44px; }}
.stApp button:focus-visible, .stApp input:focus-visible, .stApp [role="radiogroup"] label:focus-within,
.stApp [data-baseweb="select"]:focus-within > div {{ outline: 3px solid {SKY} !important;
  outline-offset: 2px; }}
.bl-wrap:focus-visible {{ outline: 3px solid {SKY}; outline-offset: 2px; }}
.stApp [data-testid="stCaptionContainer"], .bl-note, .bl-hero p, .bl-card .s {{ color: #a8b5c9; }}
@media (prefers-reduced-motion: reduce) {{
  *, *::before, *::after {{ animation: none !important; transition: none !important; }}
}}
</style>
"""


def apply() -> None:
    st.markdown(_CSS, unsafe_allow_html=True)


def html(markup: str) -> None:
    """Render a block of HTML (collapsed to one line so Markdown never treats it as code)."""
    st.markdown("".join(line.strip() for line in markup.splitlines()), unsafe_allow_html=True)


def section(title: str) -> None:
    html(f'<div class="bl-sec">{escape(title)}</div>')


def hero(title: str, text: str) -> None:
    html(f'<div class="bl-hero"><b>{escape(title)}</b><p>{text}</p></div>')


def sign_class(value: float | None) -> str:
    if value is None:
        return "dim"
    return "pos" if value > 0 else "neg" if value < 0 else ""


def arrow(text: str, value: float | None) -> str:
    """Prefix a figure with ▲ / ▼ so gain and loss never rely on colour alone."""
    if value is None or value == 0:
        return text
    return f"{'▲' if value > 0 else '▼'} {text}"


def cards(items: Sequence[dict[str, Any]]) -> None:
    """Each item: ``title``, ``value``, optional ``tone`` (pos|neg), ``lines`` (html), ``color``."""
    out = ['<div class="bl-grid">']
    for n, it in enumerate(items):
        color = it.get("color") or ACCENTS[n % len(ACCENTS)]
        out.append(
            f'<div class="bl-card" style="--c:{color}">'
            f'<div class="t">{escape(str(it["title"]))}</div>'
            f'<div class="v {it.get("tone", "")}">{escape(str(it["value"]))}</div>'
            f'<div class="s">{"<br>".join(it.get("lines", []))}</div></div>'
        )
    out.append("</div>")
    html("".join(out))


def table(
    columns: Sequence[str], rows: Sequence[Sequence[Any]], *, height: int | None = None
) -> None:
    """``rows`` cells are plain text or ``(text, css_class)``; ``("<chip>", ...)`` is not
    supported, pass ``(html, "raw")`` for trusted markup."""
    head = "".join(f"<th>{escape(c)}</th>" for c in columns)
    body = []
    for row in rows:
        cells = []
        for cell in row:
            text, cls = cell if isinstance(cell, tuple) else (cell, "")
            inner = text if cls == "raw" else escape(str(text))
            cells.append(f'<td class="{"" if cls == "raw" else cls}">{inner}</td>')
        body.append(f"<tr>{''.join(cells)}</tr>")
    style = f' style="--h:{height}px"' if height else ""
    html(
        f'<div class="bl-wrap"{style} tabindex="0" role="region" aria-label="data table"><table class="bl"><thead><tr>{head}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )


def chip(status: str) -> str:
    kind = "SKIPPED" if status.startswith("SKIPPED") else status
    label = "SKIPPED" if kind == "SKIPPED" else status
    return f'<span class="chip {kind}">{escape(label)}</span>'
