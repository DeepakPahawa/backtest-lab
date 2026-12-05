"""CSV / Excel export of a run's trades, metrics and equity curve (or any trade selection)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from backtestlab.results.metrics import grouped_stats
from backtestlab.results.store import ResultStore

EXCEL_GROUPS = ("symbol", "industry", "sector", "timeframe", "year", "exit_reason")


def _naive(df: pd.DataFrame) -> pd.DataFrame:
    """Excel cannot hold timezones: IST wall-clock times, JSON columns as text."""
    out = df.copy()
    for c in out.columns:
        col = out[c]
        if isinstance(col.dtype, pd.DatetimeTZDtype):
            out[c] = col.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        elif col.dtype == object and col.map(lambda v: isinstance(v, (dict, list))).any():
            out[c] = col.map(lambda v: "" if v is None else str(v))
    return out


def export_trades(trades: pd.DataFrame, path: str | Path) -> Path:
    """Write a trade selection to ``.csv`` or ``.xlsx`` (by extension); the workbook gets a
    sheet of trades plus success-rate sheets by symbol / industry / timeframe / year."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix.lower() == ".xlsx":
        with pd.ExcelWriter(out, engine="openpyxl") as xl:
            _naive(trades).to_excel(xl, sheet_name="trades", index=False)
            for g in EXCEL_GROUPS:
                if g in trades.columns and len(trades):
                    grouped_stats(trades, [g]).to_excel(xl, sheet_name=f"by_{g}", index=False)
    else:
        _naive(trades).to_csv(out, index=False)
    return out


def export_run(
    store: ResultStore, run_id: str, out_dir: str | Path, fmt: str = "csv"
) -> list[Path]:
    """``fmt='csv'``: ``<run>_trades.csv``, ``_metrics.csv``, ``_equity.csv`` in ``out_dir``.
    ``fmt='xlsx'``: one ``<run>.xlsx`` with run, metrics, trades, equity and group sheets."""
    rid = store.resolve(run_id)
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    trades = store.trades([rid])
    metrics = store.metrics(rid, scope=None)
    equity = store.equity(rid).rename_axis("timestamp").reset_index()
    run = store.run(rid)
    run_sheet = pd.DataFrame([(k, _cell(v)) for k, v in run.items()], columns=["field", "value"])
    if fmt == "xlsx":
        path = d / f"{rid}.xlsx"
        with pd.ExcelWriter(path, engine="openpyxl") as xl:
            run_sheet.to_excel(xl, sheet_name="run", index=False)
            metrics[metrics["scope"] == "overall"].to_excel(xl, sheet_name="metrics", index=False)
            metrics[metrics["scope"] != "overall"].to_excel(
                xl, sheet_name="metrics_by_group", index=False
            )
            _naive(trades).to_excel(xl, sheet_name="trades", index=False)
            _naive(equity).to_excel(xl, sheet_name="equity", index=False)
        return [path]
    if fmt != "csv":
        raise ValueError(f"Unknown export format {fmt!r}; use csv or xlsx")
    paths = [d / f"{rid}_trades.csv", d / f"{rid}_metrics.csv", d / f"{rid}_equity.csv"]
    _naive(trades).to_csv(paths[0], index=False)
    metrics.to_csv(paths[1], index=False)
    _naive(equity).to_csv(paths[2], index=False)
    return paths


def _cell(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        return str(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v
