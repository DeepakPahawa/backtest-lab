"""HTML tearsheet of one stored run: headline numbers, success rate with its Wilson interval,
equity and drawdown, benchmarks, breakdowns by symbol / industry / year / exit reason, the
R-multiple distribution and the trade list. One self-contained file (Plotly from its CDN)."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

import pandas as pd

from backtestlab.results.metrics import drawdown, grouped_stats
from backtestlab.results.store import ResultStore

DASH = "\u2013"
LIGHT = {"line": "#257de0", "dd": "#ec4647", "grid": "#e6e6e6", "text": "#666666"}
DARK = {"line": "#338ced", "dd": "#eb6263", "grid": "#333333", "text": "#9c9c9c"}

CSS = """
.viz-root { color-scheme: light; --surface-1:#ffffff; --surface-2:#f6f6f6;
  --text-primary:#191919; --text-secondary:#666666; --border:#e2e2e2;
  --good:#008a17; --warn:#a86b00; --bad:#c62828; }
@media (prefers-color-scheme: dark) { .viz-root { color-scheme: dark;
  --surface-1:#191919; --surface-2:#222222; --text-primary:#efefef;
  --text-secondary:#9c9c9c; --border:#333333; --good:#0aac23; --warn:#e0a52a; --bad:#eb6263; } }
body { margin:0; }
.viz-root { background:var(--surface-1); color:var(--text-primary);
  font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif; padding:24px 32px; }
h1 { font-size:20px; margin:0 0 4px; } h2 { font-size:15px; margin:28px 0 8px; }
.sub { color:var(--text-secondary); margin:0 0 16px; }
.tiles { display:grid; grid-template-columns:repeat(auto-fill,minmax(150px,1fr)); gap:10px; }
.tile { background:var(--surface-2); border-radius:8px; padding:10px 12px; }
.tile .k { color:var(--text-secondary); font-size:12px; }
.tile .v { font-size:20px; font-variant-numeric:tabular-nums; margin-top:2px; }
.tile .n { color:var(--text-secondary); font-size:12px; }
.flag { display:inline-block; padding:2px 8px; border-radius:10px; font-size:12px;
  border:1px solid currentColor; }
.flag.low { color:var(--warn); } .flag.ok { color:var(--good); }
table { border-collapse:collapse; font-variant-numeric:tabular-nums; font-size:13px; }
th,td { padding:4px 10px; border-bottom:1px solid var(--border); text-align:right; }
th { color:var(--text-secondary); font-weight:500; position:sticky; top:0;
  background:var(--surface-1); }
td:first-child, th:first-child { text-align:left; }
.scroll { max-height:420px; overflow:auto; border:1px solid var(--border); border-radius:6px; }
.chart { width:100%; height:300px; }
.meta td { text-align:left; } .meta td:first-child { color:var(--text-secondary); }
"""

KPIS = (
    ("success_rate", "Success rate", "pct"),
    ("trades", "Trades", "int"),
    ("expectancy", "Expectancy / trade", "inr"),
    ("expectancy_r", "Expectancy (R)", "r"),
    ("profit_factor", "Profit factor", "x"),
    ("payoff_ratio", "Payoff ratio", "x"),
    ("net_pnl", "Net P&L", "inr"),
    ("total_return_pct", "Total return", "pct"),
    ("cagr_pct", "CAGR", "pct"),
    ("max_drawdown_pct", "Max drawdown", "pct"),
    ("sharpe", "Sharpe", "x"),
    ("sortino", "Sortino", "x"),
    ("calmar", "Calmar", "x"),
    ("exposure_pct", "Exposure", "pct"),
    ("avg_bars_held", "Avg bars held", "x"),
    ("best_trade", "Best trade", "inr"),
    ("worst_trade", "Worst trade", "inr"),
    ("longest_win_streak", "Longest win streak", "int"),
    ("longest_loss_streak", "Longest loss streak", "int"),
)


def fmt(v: Any, kind: str = "x") -> str:  # noqa: PLR0911
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return DASH
    if isinstance(v, str):
        return v
    v = float(v)
    if kind == "pct":
        return f"{v:,.2f}%"
    if kind == "inr":
        return f"{'-' if v < 0 else ''}₹{abs(v):,.0f}"
    if kind == "int":
        return f"{v:,.0f}"
    if kind == "r":
        return f"{v:+.2f}R"
    return f"{v:,.2f}"


def _table(df: pd.DataFrame, formats: dict[str, str] | None = None) -> str:
    formats = formats or {}
    head = "".join(f"<th>{html.escape(str(c))}</th>" for c in df.columns)
    body = []
    for _, row in df.iterrows():
        cells = "".join(
            f"<td>{html.escape(fmt(row[c], formats.get(c, 'x')))}</td>" for c in df.columns
        )
        body.append(f"<tr>{cells}</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


GROUP_FORMATS = {
    "trades": "int",
    "success_rate": "pct",
    "expectancy": "inr",
    "expectancy_r": "r",
    "net_pnl": "inr",
}


def _group_table(trades: pd.DataFrame, by: str) -> str:
    g = grouped_stats(trades, [by])
    if g.empty:
        return "<p class='sub'>No trades.</p>"
    g = g.sort_values("trades", ascending=False)
    ci = [
        f"{fmt(lo, 'pct')} {DASH} {fmt(hi, 'pct')}" if pd.notna(lo) else DASH
        for lo, hi in zip(g["success_rate_low"], g["success_rate_high"], strict=True)
    ]
    view = pd.DataFrame(
        {
            by: g[by].astype(str),
            "trades": g["trades"],
            "success_rate": g["success_rate"],
            "95% CI": ci,
            "expectancy": g.get("expectancy"),
            "expectancy_r": g.get("expectancy_r"),
            "net_pnl": g.get("net_pnl"),
            "confidence": g["confidence"],
        }
    )
    return f"<div class='scroll'>{_table(view, GROUP_FORMATS)}</div>"


def render(store: ResultStore, run_id: str, max_trades: int = 500) -> str:
    rid = store.resolve(run_id)
    run = store.run(rid)
    o = store.overall(rid)
    trades = store.trades([rid])
    eq = store.equity(rid)
    dd = drawdown(eq) * 100 if len(eq) else eq

    conf = str(o.get("confidence") or "")
    flag = (
        f"<span class='flag {'ok' if conf == 'ok' else 'low'}'>"
        f"{'⚠ ' if conf != 'ok' else '✓ '}{html.escape(conf)}</span>"
    )
    lo, hi = o.get("success_rate_low"), o.get("success_rate_high")
    ci = f"95% CI {fmt(lo, 'pct')} &ndash; {fmt(hi, 'pct')}" if lo is not None else ""
    tiles = []
    for key, label, kind in KPIS:
        note = ""
        if key == "success_rate":
            note = (
                f"{fmt(o.get('successes'), 'int')} success · {fmt(o.get('failures'), 'int')} "
                f"failure · {fmt(o.get('breakevens'), 'int')} breakeven<br>{ci}"
            )
        tiles.append(
            f"<div class='tile'><div class='k'>{label}</div>"
            f"<div class='v'>{fmt(o.get(key), kind)}</div><div class='n'>{note}</div></div>"
        )

    bench_rows = [
        ("Strategy", o.get("total_return_pct")),
        ("Buy & hold (traded symbols, equal weight)", o.get("benchmark_bh_return_pct")),
        (f"Index: {o.get('benchmark_index') or DASH}", o.get("benchmark_index_return_pct")),
    ]
    bench = pd.DataFrame(bench_rows, columns=["", "return"])
    bench["vs strategy (pp)"] = [
        None if v is None or o.get("total_return_pct") is None else o["total_return_pct"] - v
        for v in bench["return"]
    ]
    bench.loc[0, "vs strategy (pp)"] = None

    meta = {
        "Run": rid,
        "Strategy": f"{run['strategy']} v{run['strategy_version']}",
        "Params": json.dumps(run["params"]),
        "Universe": html.escape(
            str(run["universe"].get("name") or ", ".join(run["universe"].get("symbols", [])[:20]))
        ),
        "Segment / execution": f"{run['segment']} · {run['execution']}",
        "Timeframes": ", ".join(run["timeframes"]),
        "Dates": f"{run['start_date']} → {run['end_date']}",
        "Capital": fmt(run["initial_capital"], "inr"),
        "Outcome rule": f"{run['outcome_classifier']} {json.dumps(run['outcome_params'])}",
        "Costs": json.dumps(run["cost_profile"]),
        "Git commit": run["git_commit"],
        "Config hash": run["config_hash"][:16],
    }
    meta_html = "".join(
        f"<tr><td>{k}</td><td>{html.escape(str(v))}</td></tr>" for k, v in meta.items()
    )

    shown = trades.tail(max_trades)
    tcols = [
        "symbol",
        "instrument",
        "side",
        "entry_time",
        "exit_time",
        "entry_price",
        "exit_price",
        "quantity",
        "net_pnl",
        "return_pct",
        "r_multiple",
        "bars_held",
        "exit_reason",
        "outcome",
        "pattern",
    ]
    tview = shown[[c for c in tcols if c in shown.columns]].copy()
    for c in ("entry_time", "exit_time"):
        if c in tview:
            tview[c] = tview[c].dt.strftime("%Y-%m-%d %H:%M")
    tview["pattern"] = tview["pattern"].fillna("")
    trade_html = _table(
        tview, {"quantity": "int", "net_pnl": "inr", "return_pct": "pct", "r_multiple": "r"}
    )

    data = {
        "x": [t.isoformat() for t in eq.index],
        "equity": [round(float(v), 2) for v in eq],
        "dd": [round(float(v), 3) for v in dd],
        "r": [round(float(v), 3) for v in trades["r_multiple"].dropna()],
        "light": LIGHT,
        "dark": DARK,
    }
    more = (
        f"<p class='sub'>Last {max_trades} of {len(trades)} trades.</p>"
        if len(trades) > max_trades
        else ""
    )
    r_block = (
        "<div id='rh' class='chart' style='height:240px'></div>"
        if data["r"]
        else "<p class='sub'>No trades had a stop, so there is no R.</p>"
    )
    title = f"{run['strategy']} · {run['timeframe']} · {rid}"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>{CSS}</style></head>
<body><div class="viz-root">
<h1>{html.escape(title)}</h1>
<p class="sub">{run["start_date"]} → {run["end_date"]} · {run["status"]} · {flag}</p>
<div class="tiles">{"".join(tiles)}</div>
<h2>Equity</h2><div id="eq" class="chart"></div>
<h2>Drawdown (%)</h2><div id="dd" class="chart" style="height:200px"></div>
<h2>Benchmarks</h2>{_table(bench, {"return": "pct", "vs strategy (pp)": "x"})}
<h2>R-multiple distribution</h2>
{r_block}
<h2>By symbol</h2>{_group_table(trades, "symbol")}
<h2>By industry</h2>{_group_table(trades, "industry")}
<h2>By year</h2>{_group_table(trades, "year")}
<h2>By exit reason</h2>{_group_table(trades, "exit_reason")}
<h2>Trades</h2>{more}<div class="scroll">{trade_html}</div>
<h2>Run</h2><table class="meta">{meta_html}</table>
</div>
<script>
const D = {json.dumps(data)};
const dark = window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches;
const C = dark ? D.dark : D.light;
const base = {{margin:{{l:60,r:16,t:8,b:36}}, paper_bgcolor:'rgba(0,0,0,0)',
  plot_bgcolor:'rgba(0,0,0,0)', font:{{color:C.text, size:12}}, showlegend:false,
  hovermode:'x unified', xaxis:{{gridcolor:C.grid, zeroline:false}},
  yaxis:{{gridcolor:C.grid, zeroline:false}}}};
const cfg = {{displaylogo:false, responsive:true}};
if (D.x.length) {{
  Plotly.newPlot('eq', [{{x:D.x, y:D.equity, type:'scatter', mode:'lines', name:'Equity',
    line:{{color:C.line, width:2}}, hovertemplate:'₹%{{y:,.0f}}<extra></extra>'}}],
    {{...base, yaxis:{{...base.yaxis, tickprefix:'₹'}}}}, cfg);
  Plotly.newPlot('dd', [{{x:D.x, y:D.dd, type:'scatter', mode:'lines', fill:'tozeroy',
    name:'Drawdown', line:{{color:C.dd, width:2}}, hovertemplate:'%{{y:.2f}}%<extra></extra>'}}],
    {{...base, yaxis:{{...base.yaxis, ticksuffix:'%'}}}}, cfg);
}}
if (D.r.length) {{
  Plotly.newPlot('rh', [{{x:D.r, type:'histogram', name:'Trades', nbinsx:40,
    marker:{{color:C.line, line:{{color: dark ? '#191919' : '#ffffff', width:2}}}},
    hovertemplate:'%{{x}}R: %{{y}} trades<extra></extra>'}}],
    {{...base, hovermode:'closest', bargap:0.02,
      xaxis:{{...base.xaxis, ticksuffix:'R', zeroline:true, zerolinecolor:C.text}}}}, cfg);
}}
</script></body></html>"""


def write_tearsheet(store: ResultStore, run_id: str, path: str | Path) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(store, run_id), encoding="utf-8")
    return out
