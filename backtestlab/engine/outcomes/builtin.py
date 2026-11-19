"""Built-in trade outcome classifiers. Select one with ``BacktestConfig.outcome_classifier``."""

from __future__ import annotations

from typing import Self

from pydantic import Field, model_validator

from backtestlab.core.enums import ExitReason, TradeOutcome
from backtestlab.core.interfaces import OutcomeClassifier, Params
from backtestlab.core.models import Trade
from backtestlab.core.outcome import classify_outcome
from backtestlab.core.registry import register_outcome_classifier


class NetPnlParams(Params):
    breakeven_band: float = Field(
        default=0.0, ge=0, description="Net P&L within +/- this many rupees is a breakeven"
    )


@register_outcome_classifier("net_pnl")
class NetPnl(OutcomeClassifier[NetPnlParams]):
    """Success when net P&L after all costs is above the breakeven band."""

    params_model = NetPnlParams

    def classify(self, trade: Trade) -> TradeOutcome:
        return classify_outcome(trade.net_pnl, self.params.breakeven_band)


class ReturnPctParams(Params):
    success_pct: float = Field(default=0.0, ge=0, description="Net return % above this = success")
    failure_pct: float = Field(
        default=0.0, ge=0, description="Net return % below minus this = failure"
    )


@register_outcome_classifier("return_pct")
class ReturnPct(OutcomeClassifier[ReturnPctParams]):
    """Success / failure by net return % of entry notional; anything between is a breakeven."""

    params_model = ReturnPctParams

    def classify(self, trade: Trade) -> TradeOutcome:
        r = trade.return_pct
        if r > self.params.success_pct:
            return TradeOutcome.SUCCESS
        if r < -self.params.failure_pct:
            return TradeOutcome.FAILURE
        return TradeOutcome.BREAKEVEN


class ExitReasonParams(Params):
    success_reasons: tuple[ExitReason, ...] = (ExitReason.TAKE_PROFIT,)
    failure_reasons: tuple[ExitReason, ...] = (ExitReason.STOP_LOSS,)
    fallback_band: float = Field(
        default=0.0, ge=0, description="Breakeven band for other exits, judged on net P&L"
    )

    @model_validator(mode="after")
    def _disjoint(self) -> Self:
        if set(self.success_reasons) & set(self.failure_reasons):
            raise ValueError("success_reasons and failure_reasons overlap")
        return self


@register_outcome_classifier("exit_reason")
class ByExitReason(OutcomeClassifier[ExitReasonParams]):
    """Target hit = success, stop hit = failure; other exits fall back to net P&L."""

    params_model = ExitReasonParams

    def classify(self, trade: Trade) -> TradeOutcome:
        if trade.exit_reason in self.params.success_reasons:
            return TradeOutcome.SUCCESS
        if trade.exit_reason in self.params.failure_reasons:
            return TradeOutcome.FAILURE
        return classify_outcome(trade.net_pnl, self.params.fallback_band)
