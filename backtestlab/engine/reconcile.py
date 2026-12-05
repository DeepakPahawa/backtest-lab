"""Explain a trade's P&L line by line, so it can be checked by hand against the rates file."""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Any

from backtestlab.core.enums import OrderSide, Product
from backtestlab.core.models import CostBreakdown, Instrument, Trade


def sample_trades(trades: Sequence[Trade], n: int, seed: int = 0) -> list[Trade]:
    """``n`` trades picked at random (seeded, so the same sample every run), in time order."""
    if n >= len(trades):
        return list(trades)
    picked = random.Random(seed).sample(range(len(trades)), n)
    return [trades[i] for i in sorted(picked)]


def _leg_lines(  # noqa: PLR0917
    label: str,
    side: OrderSide,
    qty: int,
    price: float,
    costs: CostBreakdown,
    when: Any,
    profile: Any,
    gst_pct: float,
    exchange: str,
) -> list[str]:
    turnover = qty * price
    out = [
        f"  {label:<5} {when:%Y-%m-%d %H:%M} {side.value:<4} {qty} @ {price:,.2f}"
        f"  turnover {turnover:,.2f}"
    ]
    if costs.slippage:
        out.append(f"        slippage                      {costs.slippage:>12,.2f}")
    if profile is None:
        out.append(f"        charges (model has no rate table){costs.charges:>9,.2f}")
        return out
    buy = side is OrderSide.BUY
    if profile.brokerage_flat is not None:
        b_rule = f"flat {profile.brokerage_flat:g}"
    elif profile.brokerage_max is not None:
        b_rule = f"min({profile.brokerage_pct:g}%, {profile.brokerage_max:g})"
    else:
        b_rule = f"{profile.brokerage_pct:g}%"
    stt_pct = profile.stt_buy_pct if buy else profile.stt_sell_pct
    rows = [
        ("brokerage", b_rule, costs.brokerage),
        ("STT", f"{stt_pct:g}%", costs.stt),
        ("exchange txn", f"{profile.txn(_exchange(exchange)):g}%", costs.exchange_txn),
        ("SEBI", f"{profile.sebi_per_crore:g}/crore", costs.sebi),
        ("stamp duty", f"{profile.stamp_buy_pct if buy else 0:g}%", costs.stamp_duty),
        ("DP charges", f"{profile.dp_per_sell if not buy else 0:g}", costs.dp_charges),
    ]
    for name, rule, value in rows:
        out.append(f"        {name:<13} {rule:<16} {value:>12,.2f}")
    base = costs.brokerage + costs.exchange_txn + costs.sebi + costs.dp_charges
    out.append(f"        {'GST':<13} {f'{gst_pct:g}% x {base:,.2f}':<16} {costs.gst:>12,.2f}")
    out.append(f"        {'leg total':<30}{costs.total:>12,.2f}")
    return out


def _exchange(text: str) -> Any:
    from backtestlab.core.enums import Exchange

    return Exchange(text)


def explain_trade(trade: Trade, instrument: Instrument | None, cost_model: Any) -> list[str]:
    """Lines reconciling ``trade``: both fills, every charge with its rate, gross and net."""
    exit_costs = CostBreakdown(
        **{
            f: max(0.0, round(getattr(trade.costs, f) - getattr(trade.entry_costs, f), 6))
            for f in CostBreakdown.model_fields
        }
    )
    side_in = trade.side.entry_order_side
    side_out = trade.side.exit_order_side
    exchange = trade.instrument.split(":", 1)[0]
    prof_in = prof_out = None
    gst = 18.0
    if instrument is not None and hasattr(cost_model, "profile"):
        product = trade.product or Product.CNC
        prof_in = cost_model.profile(instrument, product, trade.entry_time.date())
        prof_out = cost_model.profile(instrument, product, trade.exit_time.date())
        gst = cost_model.schedule.gst_pct
    lines = [
        f"{trade.trade_id}: {trade.instrument} {trade.side.value} "
        f"{trade.product.value if trade.product else ''} qty {trade.quantity}  "
        f"exit {trade.exit_reason.value}",
        *_leg_lines(
            "entry",
            side_in,
            trade.quantity,
            trade.entry_price,
            trade.entry_costs,
            trade.entry_time,
            prof_in,
            gst,
            exchange,
        ),
        *_leg_lines(
            "exit",
            side_out,
            trade.quantity,
            trade.exit_price,
            exit_costs,
            trade.exit_time,
            prof_out,
            gst,
            exchange,
        ),
        f"  gross  {trade.side.sign:+d} x ({trade.exit_price:,.2f} - {trade.entry_price:,.2f})"
        f" x {trade.quantity} = {trade.gross_pnl:,.2f}",
        f"  costs  {trade.entry_costs.total:,.2f} + {exit_costs.total:,.2f} = "
        f"{trade.costs.total:,.2f}",
        f"  net    {trade.gross_pnl:,.2f} - {trade.costs.total:,.2f} = {trade.net_pnl:,.2f}",
    ]
    return lines


__all__ = ["explain_trade", "sample_trades"]
