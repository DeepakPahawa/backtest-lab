"""Stored backtest runs: listing, trades, metrics, equity, leaderboards and chart payloads."""

from __future__ import annotations

from typing import Any

import pandas as pd

from backtestlab.core import registry
from backtestlab.core.timeframe import Timeframe
from backtestlab.results import leaderboard as lb
from backtestlab.results.metrics import drawdown
from backtestlab.results.store import ResultsError, ResultStore
from backtestlab.services.common import NotFoundError, clean, get_ctx, records

OVERLAY_RATIO = (0.5, 2.0)
"""Indicators whose level is within this multiple of the price are drawn on the price pane."""


def iso(t: Any) -> str:
    return str(pd.Timestamp(t).isoformat())


def open_store() -> ResultStore:
    return ResultStore.open(get_ctx().settings.results_url)


def resolve_run(store: ResultStore, run_id: str) -> str:
    try:
        return store.resolve(run_id)
    except ResultsError as exc:
        raise NotFoundError(str(exc)) from exc


def list_runs(
    strategy: str | None = None, status: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    df = open_store().runs(strategy=strategy, status=status, limit=limit)
    return records(df.drop(columns=["data_snapshot", "cost_profile"], errors="ignore"))


def get_run(run_id: str) -> dict[str, Any]:
    store = open_store()
    rid = resolve_run(store, run_id)
    run = store.run(rid)
    run["overall"] = store.overall(rid)
    return clean(run)


def run_trades(run_id: str, symbol: str | None = None, outcome: str | None = None) -> list[Any]:
    store = open_store()
    rid = resolve_run(store, run_id)
    filters: dict[str, Any] = {}
    if symbol:
        filters["symbol"] = symbol.upper()
    if outcome:
        filters["outcome"] = outcome.upper()
    df = store.trades([rid], **filters)
    df = df.drop(columns=["signal_metadata", "cost_breakdown"], errors="ignore")
    return records(df)


def run_metrics(run_id: str, scope: str | None = None) -> list[dict[str, Any]]:
    store = open_store()
    rid = resolve_run(store, run_id)
    return records(store.metrics(rid, scope))


def run_equity(run_id: str) -> dict[str, Any]:
    store = open_store()
    rid = resolve_run(store, run_id)
    eq = store.equity(rid)
    dd = drawdown(eq) * 100.0 if len(eq) else eq
    return {
        "run_id": rid,
        "points": [
            {"time": iso(t), "equity": float(v), "drawdown_pct": float(d)}
            for (t, v), d in zip(eq.items(), dd, strict=True)
        ],
    }


def delete_run(run_id: str) -> None:
    store = open_store()
    store.delete_run(resolve_run(store, run_id))


def leaderboard(
    group_by: list[str],
    *,
    sort_by: str = "success_rate",
    min_trades: int = 0,
    latest_only: bool = True,
    top: int | None = None,
    **filters: Any,
) -> list[dict[str, Any]]:
    trades = open_store().trades(latest_only=latest_only, **{k: v for k, v in filters.items() if v})
    try:
        board = lb.leaderboard(trades, group_by, sort_by=sort_by, min_trades=min_trades, top=top)
    except ValueError as exc:
        from backtestlab.services.common import ServiceError

        raise ServiceError(str(exc), 422) from exc
    return records(board)


# --------------------------------------------------------------------------- chart payload


def _find_instrument(ctx: Any, symbol: str, tf: Timeframe) -> Any:
    for ex in ("NSE", "BSE"):
        info = ctx.store.series_info(f"{ex}:{symbol.upper()}", tf.base)
        if info is not None:
            return info.instrument
    raise NotFoundError(f"No stored {tf.base.value} data for {symbol.upper()}")


def _indicator_series(
    strategy: Any, bars: pd.DataFrame, primary: Timeframe
) -> list[dict[str, Any]]:
    from backtestlab.engine.mtf import compute_indicators

    declared = getattr(strategy, "declared_indicators", strategy.required_indicators)()
    reqs = [r for r in declared if r.timeframe in (None, primary)]
    if not reqs:
        return []
    full = compute_indicators(bars, reqs)
    price = float(bars["close"].median()) or 1.0
    out = []
    for col in [c for c in full.columns if c not in bars.columns]:
        s = full[col].astype(float)
        lvl = float(s.abs().median()) if s.notna().any() else 0.0
        overlay = OVERLAY_RATIO[0] * price <= lvl <= OVERLAY_RATIO[1] * price
        out.append(
            {
                "name": col,
                "pane": "price" if overlay else "separate",
                "points": [
                    {"time": iso(t), "value": None if pd.isna(v) else float(v)}
                    for t, v in s.items()
                ],
            }
        )
    return out


def run_chart(
    run_id: str,
    symbol: str,
    *,
    patterns: bool = True,
    candlestick_patterns: bool = False,
    max_bars: int = 1500,
) -> dict[str, Any]:
    """Bars + the strategy's indicators + the run's trades + detected patterns for one symbol."""
    from backtestlab.engine.mtf import TimeframePlan
    from backtestlab.patterns.scan import scan_bars, select_detectors

    ctx = get_ctx()
    store = open_store()
    rid = resolve_run(store, run_id)
    run = store.run(rid)
    strategy = registry.strategies.create(run["strategy"], run["params"] or {})
    primary = TimeframePlan.for_strategy(strategy, Timeframe.parse(run["timeframe"])).primary
    inst = _find_instrument(ctx, symbol, primary)
    bars = ctx.loader.load(inst, primary, None, None)
    trades = store.trades([rid], symbol=symbol.upper())
    # window: the run's range, widened a little around the trades, capped at max_bars
    lo = pd.Timestamp(run["start_date"], tz=bars.index.tz)
    hi = pd.Timestamp(run["end_date"], tz=bars.index.tz) + pd.Timedelta(days=1)
    if len(trades):
        lo = min(lo, pd.Timestamp(trades["entry_time"].min()))
        hi = max(hi, pd.Timestamp(trades["exit_time"].max()))
    window = bars[(bars.index >= lo) & (bars.index < hi)]
    window = window if len(window) else bars
    shown = window.tail(max_bars)
    ind = _indicator_series(strategy, bars, primary)
    cutoff = shown.index[0].isoformat() if len(shown) else ""
    for s in ind:
        s["points"] = [p for p in s["points"] if p["time"] >= cutoff]
    found: list[dict[str, Any]] = []
    if patterns and len(shown):
        kinds = ["chart", *(["candlestick"] if candlestick_patterns else [])]
        for kind in kinds:
            dets = select_detectors([], kind)
            for f in scan_bars(bars, dets, since=shown.index[0]):
                e = f.event
                found.append(
                    {
                        "pattern": e.pattern,
                        "detector": f.detector.name,
                        "kind": f.detector.kind,
                        "bias": e.bias,
                        "confirmed_at": e.timestamp.isoformat(),
                        "start": e.start.isoformat() if e.start else None,
                        "end": e.end.isoformat() if e.end else None,
                        "level": e.level,
                        "target": e.target,
                        "invalidation": e.invalidation,
                        "confidence": e.confidence,
                        "outcome": f.outcome.outcome.value,
                        "points": [
                            {"label": p.label, "time": p.timestamp.isoformat(), "price": p.price}
                            for p in e.points
                        ],
                        "lines": [
                            {
                                "label": ln.label,
                                "start": ln.start.isoformat(),
                                "start_price": ln.start_price,
                                "end": ln.end.isoformat(),
                                "end_price": ln.end_price,
                            }
                            for ln in e.lines
                        ],
                    }
                )
    cols = [
        "entry_time",
        "entry_price",
        "exit_time",
        "exit_price",
        "side",
        "outcome",
        "net_pnl",
        "exit_reason",
        "quantity",
        "r_multiple",
    ]
    in_view = (
        trades[trades["exit_time"] >= pd.Timestamp(cutoff)] if len(trades) and cutoff else trades
    )
    bar_view = shown[["open", "high", "low", "close", "volume"]]
    bar_rows = bar_view.reset_index(names="time").assign(
        time=lambda d: d["time"].map(lambda t: t.isoformat())
    )
    return clean(
        {
            "run_id": rid,
            "symbol": symbol.upper(),
            "timeframe": primary.value,
            "strategy": run["strategy"],
            "bars": records(bar_rows),
            "indicators": ind,
            "trades": records(in_view[cols]) if len(in_view) else [],
            "patterns": found,
        }
    )
