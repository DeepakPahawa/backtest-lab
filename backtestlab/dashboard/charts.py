"""Plotly figures for the dashboard. Pure functions of the API's JSON, so they are testable."""

from __future__ import annotations

from bisect import bisect_left
from typing import Any

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

SUCCESS = "#1b873f"
FAILURE = "#c8312b"
NEUTRAL = "#8a8f98"
UP, DOWN = "#26a69a", "#ef5350"
INDICATOR_COLORS = ["#1f77b4", "#ff7f0e", "#9467bd", "#8c564b", "#e377c2", "#17becf"]
OUTCOME_COLOR = {"SUCCESS": SUCCESS, "FAILURE": FAILURE, "BREAKEVEN": NEUTRAL}
BIAS_COLOR = {"bullish": SUCCESS, "bearish": FAILURE, "neutral": NEUTRAL}


def ts(value: str) -> str:
    """API timestamps are IST ISO strings; drop the offset so Plotly shows the clock as-is."""
    return value[:19]


def _breaks(intraday: bool) -> list[dict[str, Any]]:
    breaks: list[dict[str, Any]] = [{"bounds": ["sat", "mon"]}]
    if intraday:
        breaks.append({"bounds": [15.5, 9.25], "pattern": "hour"})
    return breaks


def equity_fig(points: list[dict[str, Any]], initial_capital: float | None = None) -> go.Figure:
    df = pd.DataFrame(points)
    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True, row_heights=[0.68, 0.32], vertical_spacing=0.04
    )
    if df.empty:
        return fig.update_layout(title="No equity data", height=420)
    x = df["time"].map(ts)
    fig.add_trace(
        go.Scatter(x=x, y=df["equity"], name="Equity", line={"color": "#1f77b4", "width": 2}),
        row=1,
        col=1,
    )
    if initial_capital:
        fig.add_hline(y=initial_capital, line={"color": NEUTRAL, "dash": "dot"}, row=1, col=1)
    fig.add_trace(
        go.Scatter(
            x=x,
            y=df["drawdown_pct"],
            name="Drawdown %",
            fill="tozeroy",
            line={"color": FAILURE, "width": 1},
        ),
        row=2,
        col=1,
    )
    fig.update_yaxes(title_text="Equity", row=1, col=1)
    fig.update_yaxes(title_text="Drawdown %", row=2, col=1)
    fig.update_layout(height=460, margin={"t": 30, "b": 10}, showlegend=False)
    return fig


def candle_fig(
    chart: dict[str, Any], *, show_patterns: bool = True, view_bars: int | None = None
) -> go.Figure:
    """Candles with the strategy's indicators, entry/exit markers and detected patterns.

    All bars are in the figure; ``view_bars`` sets how many of the latest are shown at first
    (drag to pan, scroll to zoom).
    """
    bars = pd.DataFrame(chart["bars"])
    separate = [i for i in chart["indicators"] if i["pane"] == "separate"]
    rows = 2 + len(separate)
    heights = [0.62, 0.12, *([0.26 / max(1, len(separate))] * len(separate))]
    fig = make_subplots(
        rows=rows, cols=1, shared_xaxes=True, row_heights=heights, vertical_spacing=0.025
    )
    if bars.empty:
        return fig.update_layout(title="No bars", height=420)
    x = bars["time"].map(ts)
    fig.add_trace(
        go.Candlestick(
            x=x,
            open=bars["open"],
            high=bars["high"],
            low=bars["low"],
            close=bars["close"],
            name=chart["symbol"],
            increasing_line_color=UP,
            decreasing_line_color=DOWN,
        ),
        row=1,
        col=1,
    )
    vol_colors = [UP if c >= o else DOWN for o, c in zip(bars["open"], bars["close"], strict=True)]
    fig.add_trace(
        go.Bar(x=x, y=bars["volume"], marker_color=vol_colors, name="Volume", showlegend=False),
        row=2,
        col=1,
    )
    for n, ind in enumerate(chart["indicators"]):
        pts = pd.DataFrame(ind["points"])
        if pts.empty:
            continue
        row = 1 if ind["pane"] == "price" else 3 + separate.index(ind)
        fig.add_trace(
            go.Scatter(
                x=pts["time"].map(ts),
                y=pts["value"],
                name=ind["name"],
                mode="lines",
                line={"width": 1.4, "color": INDICATOR_COLORS[n % len(INDICATOR_COLORS)]},
            ),
            row=row,
            col=1,
        )
        fig.update_yaxes(title_text=ind["name"] if row > 1 else None, row=row, col=1)
    _trade_markers(fig, chart["trades"])
    if show_patterns:
        _pattern_overlays(fig, chart["patterns"], list(x))
        seen = bars.tail(view_bars) if view_bars else bars
        lo, hi = float(seen["low"].min()), float(seen["high"].max())
        pad = (hi - lo) * 0.04
        fig.update_yaxes(range=[lo - pad, hi + pad], row=1, col=1)  # not stretched by targets
    intraday = chart["timeframe"] in ("1H", "4H")
    fig.update_xaxes(rangebreaks=_breaks(intraday), rangeslider_visible=False)
    if view_bars and len(x) > view_bars:
        fig.update_xaxes(range=[x.iloc[-view_bars], x.iloc[-1]])
    fig.update_layout(
        height=620 + 120 * len(separate),
        margin={"t": 30, "b": 10},
        legend={"orientation": "h", "y": 1.03},
        hovermode="x unified",
    )
    return fig


def _trade_markers(fig: go.Figure, trades: list[dict[str, Any]]) -> None:
    for outcome, color in OUTCOME_COLOR.items():
        sel = [t for t in trades if t["outcome"] == outcome]
        if not sel:
            continue
        for t in sel:  # entry -> exit path, coloured by outcome
            fig.add_trace(
                go.Scatter(
                    x=[ts(t["entry_time"]), ts(t["exit_time"])],
                    y=[t["entry_price"], t["exit_price"]],
                    mode="lines",
                    line={"color": color, "width": 1, "dash": "dot"},
                    hoverinfo="skip",
                    showlegend=False,
                ),
                row=1,
                col=1,
            )
        text = [
            f"{t['side']} {t['quantity']} · {t['exit_reason']}<br>net {t['net_pnl']:,.0f}"
            for t in sel
        ]
        fig.add_trace(
            go.Scatter(
                x=[ts(t["entry_time"]) for t in sel],
                y=[t["entry_price"] for t in sel],
                mode="markers",
                marker={
                    "symbol": "triangle-up",
                    "size": 11,
                    "color": color,
                    "line": {"width": 1, "color": "white"},
                },
                name=f"Entry ({outcome.lower()})",
                text=text,
                hovertemplate="%{text}<extra>entry</extra>",
            ),
            row=1,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=[ts(t["exit_time"]) for t in sel],
                y=[t["exit_price"] for t in sel],
                mode="markers",
                marker={
                    "symbol": "x",
                    "size": 10,
                    "color": color,
                    "line": {"width": 2, "color": color},
                },
                name=f"Exit ({outcome.lower()})",
                text=text,
                hovertemplate="%{text}<extra>exit</extra>",
            ),
            row=1,
            col=1,
        )


PROJECT_BARS = 25
"""Bars a pattern's level / target / invalidation lines are drawn for after confirmation."""


def _pattern_overlays(fig: go.Figure, patterns: list[dict[str, Any]], xs: list[str]) -> None:
    for p in patterns:
        color = BIAS_COLOR.get(p["bias"], NEUTRAL)
        for ln in p.get("lines", []):
            fig.add_trace(
                go.Scatter(
                    x=[ts(ln["start"]), ts(ln["end"])],
                    y=[ln["start_price"], ln["end_price"]],
                    mode="lines",
                    line={"color": color, "width": 1.2},
                    opacity=0.7,
                    name=p["pattern"],
                    showlegend=False,
                    hoverinfo="skip",
                ),
                row=1,
                col=1,
            )
        pts = p.get("points", [])
        if pts:
            fig.add_trace(
                go.Scatter(
                    x=[ts(q["time"]) for q in pts],
                    y=[q["price"] for q in pts],
                    mode="markers",
                    text=[q["label"] for q in pts],
                    marker={"symbol": "diamond", "size": 7, "color": color, "opacity": 0.8},
                    name=p["pattern"].replace("_", " "),
                    showlegend=False,
                    hovertemplate="%{text} · " + f"{p['pattern']} ({p['outcome']})<extra></extra>",
                ),
                row=1,
                col=1,
            )
        at = ts(p["confirmed_at"])
        end_x = xs[min(len(xs) - 1, bisect_left(xs, at) + PROJECT_BARS)]
        fig.add_trace(
            go.Scatter(
                x=[at],
                y=[p["level"]] if p.get("level") is not None else [None],
                mode="markers",
                marker={
                    "symbol": "star",
                    "size": 13,
                    "color": color,
                    "line": {"width": 1, "color": "white"},
                },
                name=f"{p['pattern'].replace('_', ' ')} confirmed",
                showlegend=False,
                hovertemplate=(
                    f"{p['pattern']} confirmed ({p['bias']}, {p['outcome']})<extra></extra>"
                ),
            ),
            row=1,
            col=1,
        )
        for key, dash in (("target", "dash"), ("invalidation", "dot")):
            if p.get(key) is not None:
                fig.add_trace(
                    go.Scatter(
                        x=[at, end_x],
                        y=[p[key], p[key]],
                        mode="lines",
                        line={"color": color, "width": 1, "dash": dash},
                        hoverinfo="skip",
                        showlegend=False,
                    ),
                    row=1,
                    col=1,
                )


def pattern_fig(detail: dict[str, Any]) -> go.Figure:
    """One stored pattern on its bars (key points, lines, level / target / invalidation)."""
    e = detail["event"]
    p = {
        "pattern": e["pattern"],
        "bias": "bullish"
        if e["direction"] == "LONG"
        else "bearish"
        if e["direction"]
        else "neutral",
        "confirmed_at": e["timestamp"],
        "level": e.get("level"),
        "target": e.get("target"),
        "invalidation": e.get("invalidation"),
        "outcome": detail["outcome"],
        "points": [
            {"label": q["label"], "time": q["timestamp"], "price": q["price"]} for q in e["points"]
        ],
        "lines": [
            {
                "label": ln["label"],
                "start": ln["start"],
                "start_price": ln["start_price"],
                "end": ln["end"],
                "end_price": ln["end_price"],
            }
            for ln in e["lines"]
        ],
    }
    chart = {
        "symbol": detail["symbol"],
        "timeframe": detail["timeframe"],
        "bars": detail["bars"],
        "indicators": [],
        "trades": [],
        "patterns": [p],
    }
    fig = candle_fig(chart)
    fig.update_layout(
        title=f"{detail['symbol']} {detail['timeframe']} · {e['pattern']} → {detail['outcome']}",
        height=560,
    )
    return fig


def heatmap_fig(
    df: pd.DataFrame, *, title: str = "", value: str = "success_rate", trades_col: str = "trades"
) -> go.Figure:
    """``df``: a pivot (rows x columns) of ``value``; cells show the rate and trade count."""
    fig = go.Figure()
    if df.empty:
        return fig.update_layout(title="No results yet", height=300)
    z = df.to_numpy(dtype=float)
    text = [["" if pd.isna(v) else f"{v:.0f}%" for v in row] for row in z]
    fig.add_trace(
        go.Heatmap(
            z=z,
            x=[str(c) for c in df.columns],
            y=[str(r) for r in df.index],
            text=text,
            texttemplate="%{text}",
            colorscale=[[0, FAILURE], [0.5, "#f5f1e6"], [1, SUCCESS]],
            zmin=0,
            zmax=100,
            colorbar={"title": "Success %"},
            hoverongaps=False,
            hovertemplate="%{y}<br>%{x}<br>success %{z:.1f}%<extra></extra>",
        )
    )
    fig.update_layout(
        title=title,
        height=max(320, 42 * len(df.index) + 160),
        margin={"t": 60, "b": 10},
        xaxis={"side": "top"},
        yaxis={"autorange": "reversed"},
    )
    return fig


POOL_COLORS = ["#34d399", "#38bdf8", "#fbbf24", "#a78bfa"]


def _dark(fig: go.Figure, height: int) -> go.Figure:
    return fig.update_layout(
        height=height,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(15,23,42,0.6)",
        font={"color": "#e2e8f0", "family": "ui-monospace, Menlo, Consolas, monospace"},
        margin={"l": 10, "r": 10, "t": 30, "b": 10},
        legend={"orientation": "h", "y": 1.1},
        xaxis={"gridcolor": "#1e293b"},
        yaxis={"gridcolor": "#1e293b"},
    )


def pool_curves_fig(results: list[dict[str, Any]], capital: float) -> go.Figure:
    """Pool value over time, one line per profit target (dark theme)."""
    fig = go.Figure()
    for i, res in enumerate(results):
        df = pd.DataFrame(res["equity"])
        if df.empty:
            continue
        fig.add_scatter(
            x=df["date"],
            y=df["pool"],
            mode="lines",
            name=f"+{res['target_pct']:g}%",
            line={"color": POOL_COLORS[i % len(POOL_COLORS)], "width": 2.5},
        )
    fig.add_hline(
        y=capital,
        line={"color": "#94a3b8", "dash": "dot"},
        annotation_text="start",
        annotation_font_color="#94a3b8",
    )
    # label each line's end value so nothing depends on hovering
    for i, res in enumerate(results):
        if res["equity"]:
            last = res["equity"][-1]
            fig.add_annotation(
                x=last["date"],
                y=last["pool"],
                text=f"+{res['target_pct']:g}%  ₹{last['pool'] / 1e5:,.1f} L",
                showarrow=False,
                xanchor="left",
                xshift=6,
                font={"color": POOL_COLORS[i % len(POOL_COLORS)], "size": 12},
            )
    return _dark(fig, 400).update_layout(
        yaxis_title="Pool value (₹)", margin={"l": 10, "r": 110, "t": 30, "b": 10}
    )


def profit_bars_fig(by_symbol: list[dict[str, Any]], color: str) -> go.Figure:
    """Profit per symbol, biggest first (losses in rose)."""
    df = pd.DataFrame(by_symbol)
    fig = go.Figure()
    if not df.empty:
        df = df.sort_values("profit")
        fig.add_bar(
            x=df["profit"],
            y=df["symbol"],
            orientation="h",
            marker_color=[color if v >= 0 else "#fb7185" for v in df["profit"]],
            text=[f"₹{v / 1e5:,.2f} L" for v in df["profit"]],
            textposition="outside",
            cliponaxis=False,
        )
    return _dark(fig, max(240, 26 * len(df) + 60)).update_layout(showlegend=False)


TOPN_COLORS = ["#34d399", "#38bdf8", "#fbbf24", "#a78bfa", "#f472b6", "#2dd4bf", "#fb923c"]
BENCH_COLOR = "#94a3b8"


def _lakh(v: float) -> str:
    return f"₹{v / 1e7:,.2f} Cr" if abs(v) >= 1e7 else f"₹{v / 1e5:,.2f} L"


def topn_curves_fig(
    results: list[dict[str, Any]], capital: float, benchmark: dict[str, Any] | None
) -> go.Figure:
    """Fund value every day, one line per Top-N category, plus the buy-and-hold benchmark."""
    fig = go.Figure()
    ends: list[tuple[str, float, str, str]] = []
    for i, res in enumerate(results):
        df = pd.DataFrame(res["equity"])
        if df.empty:
            continue
        color = TOPN_COLORS[i % len(TOPN_COLORS)]
        name = f"Top {res['top_n']}"
        fig.add_scatter(
            x=df["date"],
            y=df["value"],
            mode="lines",
            name=name,
            line={"color": color, "width": 2.4},
            hovertemplate=name + " %{x}<br>₹%{y:,.0f}<extra></extra>",
        )
        ends.append((df["date"].iloc[-1], float(df["value"].iloc[-1]), name, color))
    if benchmark:
        df = pd.DataFrame(benchmark["equity"])
        name = f"{benchmark['symbol']} buy & hold"
        fig.add_scatter(
            x=df["date"],
            y=df["value"],
            mode="lines",
            name=name,
            line={"color": BENCH_COLOR, "width": 1.6, "dash": "dash"},
            hovertemplate=name + " %{x}<br>₹%{y:,.0f}<extra></extra>",
        )
        ends.append(
            (df["date"].iloc[-1], float(df["value"].iloc[-1]), benchmark["symbol"], BENCH_COLOR)
        )
    fig.add_hline(y=capital, line={"color": "#475569", "dash": "dot"})
    # end labels, nudged apart so they never overlap
    ends.sort(key=lambda e: e[1])
    # ~5% of the plotted range keeps 12px labels apart at the chart's 440px height
    every = [p["value"] for r in results for p in r["equity"]]
    every += [p["value"] for p in benchmark["equity"]] if benchmark else []
    every.append(capital)
    gap = (max(every) - min(every)) * 0.05
    placed: list[float] = []
    for x, y, name, color in ends:
        ly = max(y, placed[-1] + gap) if placed else y
        placed.append(ly)
        fig.add_annotation(
            x=x,
            y=ly,
            text=f"{name}  {_lakh(y)}",
            showarrow=False,
            xanchor="left",
            xshift=6,
            font={"color": color, "size": 12},
        )
    return _dark(fig, 440).update_layout(
        yaxis_title="Fund value (₹)",
        yaxis_tickformat=",.0f",
        hovermode="x unified",
        margin={"l": 10, "r": 150, "t": 30, "b": 10},
    )


def yearly_growth_fig(
    results: list[dict[str, Any]], capital: float, benchmark: dict[str, Any] | None
) -> go.Figure:
    """Fund value at each year end, grouped by year, one bar per category."""
    fig = go.Figure()
    for i, res in enumerate(results):
        years = [str(y["year"]) for y in res["yearly"]]
        vals = [y["end_value"] for y in res["yearly"]]
        fig.add_bar(
            x=years,
            y=vals,
            name=f"Top {res['top_n']}",
            marker_color=TOPN_COLORS[i % len(TOPN_COLORS)],
            customdata=[y["return_pct"] for y in res["yearly"]],
            hovertemplate=f"Top {res['top_n']} · %{{x}}<br>₹%{{y:,.0f}} (%{{customdata:+.1f}}% "
            "in the year)<extra></extra>",
        )
    if benchmark:
        fig.add_bar(
            x=[str(y["year"]) for y in benchmark["yearly"]],
            y=[y["end_value"] for y in benchmark["yearly"]],
            name=f"{benchmark['symbol']} buy & hold",
            marker_color=BENCH_COLOR,
            marker_pattern_shape="/",
            customdata=[y["return_pct"] for y in benchmark["yearly"]],
            hovertemplate="%{x}<br>₹%{y:,.0f} (%{customdata:+.1f}% in the year)<extra></extra>",
        )
    fig.add_hline(y=capital, line={"color": "#475569", "dash": "dot"})
    return _dark(fig, 420).update_layout(
        barmode="group",
        yaxis_title="Fund value at year end (₹)",
        yaxis_tickformat=",.0f",
        bargap=0.18,
    )


def pnl_hist_fig(trades: list[dict[str, Any]]) -> go.Figure:
    """Net P&L % of closed trades: wins in emerald, losses in rose."""
    df = pd.DataFrame([t for t in trades if t["status"] in ("WIN", "LOSS")])
    fig = go.Figure()
    if not df.empty:
        lo, hi = float(df["pnl_pct"].min()), float(df["pnl_pct"].max())
        size = max((hi - lo) / 40, 0.25)
        for status, color in (("LOSS", "#fb7185"), ("WIN", "#34d399")):
            part = df[df["status"] == status]
            fig.add_histogram(
                x=part["pnl_pct"],
                name=f"{status} ({len(part)})",
                marker_color=color,
                xbins={"size": size},
                hovertemplate="%{x}%: %{y} trades<extra></extra>",
            )
    return _dark(fig, 300).update_layout(
        barmode="overlay", xaxis_title="Net P&L per trade (%)", yaxis_title="Trades"
    )


def income_fig(periods: list[dict[str, Any]], title: str) -> go.Figure:
    """Realised income per period (month or year): profit in green, loss in red."""
    x = [p["period"] for p in periods]
    income = [p["income"] for p in periods]
    fig = go.Figure()
    fig.add_bar(
        x=x,
        y=income,
        name="Income (closed trades)",
        marker_color=[SUCCESS if v >= 0 else FAILURE for v in income],
        customdata=[[p["trades"], p["wins"], p["return_pct"]] for p in periods],
        hovertemplate="%{x}<br>Income ₹%{y:,.0f}<br>%{customdata[0]} trades closed "
        "(%{customdata[1]} wins)<br>Fund %{customdata[2]:+.2f}% in the period<extra></extra>",
    )
    fig.add_scatter(
        x=x,
        y=[p["equity_change"] for p in periods],
        name="Fund change incl. open positions",
        mode="lines+markers",
        line={"color": "#38bdf8", "width": 2},
    )
    return _dark(fig, 360).update_layout(
        title=title, yaxis_title="₹", yaxis_tickformat=",.0f", bargap=0.2
    )
