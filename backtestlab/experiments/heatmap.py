"""Parameter-stability heatmaps from a job's stored stability grid: text for the terminal and
an interactive HTML file (Plotly)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _fmt(v: Any) -> str:
    return f"{v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)


def ascii_heatmap(stab: dict[str, Any], objective: str) -> str:
    """A table of the objective over the two params; the chosen cell is marked ``*``."""
    xs, ys, z = stab["x"], stab["y"], stab["z"]
    bi, bj = stab["best"]
    xp, yp = stab["x_param"], stab.get("y_param")
    head = [f"{yp or ''}\\{xp}".ljust(10), *[_fmt(x).rjust(9) for x in xs]]
    lines = [
        f"{objective} by {xp}"
        + (f" x {yp}" if yp else "")
        + "  (* = chosen, . = no result: not tried or too few trades)"
    ]
    lines.append(" ".join(head))
    for j, y in enumerate(ys):
        cells = []
        for i in range(len(xs)):
            v = z[j][i]
            txt = "." if v is None else f"{v:.3g}"
            if (i, j) == (bi, bj):
                txt += "*"
            cells.append(txt.rjust(9))
        lines.append(" ".join([(_fmt(y) if yp else "").ljust(10), *cells]))
    ratio = stab.get("neighbour_ratio")
    share = stab.get("positive_share")
    lines.append(
        "neighbour ratio: "
        + ("n/a" if ratio is None else f"{ratio:.2f}")
        + "   positive share: "
        + ("n/a" if share is None else f"{share:.0%}")
    )
    return "\n".join(lines)


def write_html(stab: dict[str, Any], objective: str, path: Path, title: str) -> Path:
    import plotly.graph_objects as go

    xs, ys = [_fmt(x) for x in stab["x"]], [_fmt(y) for y in stab["y"]]
    fig = go.Figure(
        go.Heatmap(
            x=xs,
            y=ys if stab.get("y_param") else [objective],
            z=stab["z"],
            colorscale="RdYlGn",
            zmid=1.0 if objective == "profit_factor" else 0.0,
            colorbar={"title": objective},
            hoverongaps=False,
        )
    )
    bi, bj = stab["best"]
    fig.add_scatter(
        x=[xs[bi]],
        y=[ys[bj] if stab.get("y_param") else objective],
        mode="markers",
        marker={"symbol": "star", "size": 16, "color": "black"},
        name="chosen",
    )
    fig.update_layout(
        title=title, xaxis_title=stab["x_param"], yaxis_title=stab.get("y_param") or ""
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(str(path), include_plotlyjs="cdn")
    return path
