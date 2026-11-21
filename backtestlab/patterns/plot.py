"""Plot a detected pattern on a candlestick chart (plotly) for visual review.

The chart shows the formation with ``pad`` bars either side, the key points (labelled), the
pattern's lines extended to the breakout, the breakout level, target and invalidation, a
marker on the confirmation bar and volume underneath. Bars after the confirmation are shown
too, so the outcome can be checked by eye; they were not used to detect the pattern.

The x axis is categorical (one slot per bar), so weekends, holidays and the overnight gap
do not leave holes.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

from backtestlab.core.interfaces import PatternEvent

if TYPE_CHECKING:
    import plotly.graph_objects as go

_COLORS = {
    "bullish": "#1a9850",
    "bearish": "#d73027",
    "neutral": "#4575b4",
    "line": "#7b3294",
    "target": "#1a9850",
    "stop": "#d73027",
    "level": "#636363",
}


def _labels(index: pd.DatetimeIndex) -> list[str]:
    intraday = bool(((index.hour != 0) | (index.minute != 0)).any())
    return list(index.strftime("%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"))


def _nearest(index: pd.DatetimeIndex, ts: Any) -> int:
    pos = int(index.searchsorted(pd.Timestamp(ts)))
    return min(max(pos, 0), len(index) - 1)


def plot_pattern(
    bars: pd.DataFrame,
    event: PatternEvent,
    *,
    pad: int = 30,
    after: int | None = None,
    title: str | None = None,
) -> go.Figure:
    """A plotly figure of ``event`` drawn over ``bars`` (any timeframe)."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    full = pd.DatetimeIndex(bars.index)
    if len(full) == 0:
        raise ValueError("no bars to plot")
    i_start = _nearest(full, event.start or event.timestamp)
    i_conf = _nearest(full, event.timestamp)
    lo = max(0, i_start - pad)
    hi = min(len(full), i_conf + 1 + (pad if after is None else after))
    win = bars.iloc[lo:hi]
    idx = pd.DatetimeIndex(win.index)
    x = _labels(idx)

    def xl(ts: Any) -> str:
        return x[_nearest(idx, ts)]

    has_volume = "volume" in win and win["volume"].notna().any()
    fig = make_subplots(
        rows=2 if has_volume else 1,
        cols=1,
        shared_xaxes=True,
        row_heights=[0.78, 0.22] if has_volume else [1.0],
        vertical_spacing=0.03,
    )
    fig.add_trace(
        go.Candlestick(
            x=x,
            open=win["open"],
            high=win["high"],
            low=win["low"],
            close=win["close"],
            name="price",
            increasing_line_color="#2ca02c",
            decreasing_line_color="#d62728",
            showlegend=False,
        ),
        row=1,
        col=1,
    )
    if has_volume:
        fig.add_trace(
            go.Bar(x=x, y=win["volume"], marker_color="#9e9e9e", name="volume", showlegend=False),
            row=2,
            col=1,
        )

    color = _COLORS[event.bias]
    for line in event.lines:
        fig.add_trace(
            go.Scatter(
                x=[xl(line.start), xl(line.end)],
                y=[line.start_price, line.end_price],
                mode="lines",
                line={"color": _COLORS["line"], "width": 2},
                name=line.label,
            ),
            row=1,
            col=1,
        )
    if event.points:
        fig.add_trace(
            go.Scatter(
                x=[xl(p.timestamp) for p in event.points],
                y=[p.price for p in event.points],
                mode="markers+text",
                text=[p.label for p in event.points],
                textposition="top center",
                marker={"color": color, "size": 10, "symbol": "diamond"},
                name="key points",
            ),
            row=1,
            col=1,
        )
    conf_x = xl(event.timestamp)
    conf_close = float(bars["close"].iloc[i_conf])
    fig.add_trace(
        go.Scatter(
            x=[conf_x],
            y=[conf_close],
            mode="markers",
            marker={"color": color, "size": 14, "symbol": "star", "line": {"width": 1}},
            name=f"confirmed ({event.bias})",
        ),
        row=1,
        col=1,
    )
    for label, value, key in (
        ("level", event.level, "level"),
        ("target", event.target, "target"),
        ("invalidation", event.invalidation, "stop"),
    ):
        if value is None:
            continue
        fig.add_trace(
            go.Scatter(
                x=[conf_x, x[-1]],
                y=[value, value],
                mode="lines",
                line={"color": _COLORS[key], "dash": "dash", "width": 1.5},
                name=f"{label} {value:,.2f}",
            ),
            row=1,
            col=1,
        )
    fig.add_vline(x=conf_x, line_dash="dot", line_color=color, opacity=0.6)
    when = pd.Timestamp(event.timestamp).strftime("%Y-%m-%d %H:%M")
    fig.update_layout(
        title=title
        or f"{event.pattern} ({event.bias}), confirmed {when}, confidence {event.confidence:.2f}",
        xaxis_rangeslider_visible=False,
        template="plotly_white",
        height=650,
        legend={"orientation": "h", "y": -0.12},
        margin={"l": 50, "r": 20, "t": 60, "b": 40},
    )
    fig.update_xaxes(type="category", nticks=12)
    return fig


def save_chart(fig: go.Figure, path: str | Path) -> Path:
    """Write ``fig`` as a standalone HTML file (plotly.js from the CDN)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(str(out), include_plotlyjs="cdn", full_html=True)
    return out


__all__ = ["plot_pattern", "save_chart"]
