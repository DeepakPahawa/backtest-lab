"""A strategy's own exit rules, applied by the trend-plan simulators (Stock Trend Plan).

The page no longer sells at a +target % it picks: the stop, trailing stop, target, time exit and
rule exit (``exit_long``) all come from the strategy's ``exits()``, so the plan and
``backtestlab strategy run`` use one definition. Rules, per position:

* **Levels** are set at the fill from the entry price and the ATR of the *signal* bar. A
  ``stop_loss: {level: ...}`` stop is the price its expression gave on the signal bar (the
  simulator skips a buy whose fill is at or below it: the setup already failed).
* **Stop** is checked on every session from the buy day on (conservative: the stop order goes in
  with the buy); a gap below it fills at the open. **Target** is checked from the day after the
  buy. If both are touched in one bar the stop wins.
* **Trailing stop** follows the best high since entry, ``atr`` x ATR of the day's close below it,
  only ever rises, and applies from the next session.
* **Rule exit** (``exit_long``) and **time exit** are decided at a close and fill at the next
  open.

Only values known at a bar's close drive the next bar's exit, so there is no lookahead.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

from backtestlab.core.exits import (
    AtrStop,
    AtrTarget,
    FixedStop,
    FixedTarget,
    IndicatorExit,
    RiskRewardTarget,
    TimeExit,
    TrailingStop,
)
from backtestlab.sdk.rules import RuleStrategy
from backtestlab.services.common import ServiceError

if TYPE_CHECKING:
    from backtestlab.services.etf_trend_plan import Panel

Atr = tuple[float, int]
"""(multiple, ATR length)."""


@dataclass(frozen=True)
class ExitPlan:
    """The exits of one strategy, in the terms the simulator needs."""

    stop_atr: Atr | None = None
    stop_pct: float | None = None
    target_atr: Atr | None = None
    target_pct: float | None = None
    target_rr: float | None = None
    trail_atr: Atr | None = None
    trail_pct: float | None = None
    trail_activate_pct: float | None = None
    time_bars: int | None = None
    on_signal: bool = False
    stop_level: bool = False
    labels: tuple[str, ...] = ()

    @property
    def atr_lengths(self) -> tuple[int, ...]:
        found = {a[1] for a in (self.stop_atr, self.target_atr, self.trail_atr) if a}
        return tuple(sorted(found))

    @property
    def has_stop(self) -> bool:
        return (
            self.stop_atr is not None
            or self.stop_pct is not None
            or self.trail_atr is not None
            or self.stop_level
        )

    @classmethod
    def from_strategy(cls, strategy: RuleStrategy) -> ExitPlan:  # noqa: PLR0912
        kw: dict[str, Any] = {}
        labels: list[str] = []
        for rule in strategy.exits():
            labels.append(rule.describe())
            if isinstance(rule, AtrStop):
                _no_timeframe(rule.timeframe)
                kw["stop_atr"] = (rule.multiple, rule.length)
            elif isinstance(rule, FixedStop):
                kw["stop_pct"] = _pct_only(rule.pct, rule.points, "stop_loss")
            elif isinstance(rule, AtrTarget):
                _no_timeframe(rule.timeframe)
                kw["target_atr"] = (rule.multiple, rule.length)
            elif isinstance(rule, FixedTarget):
                kw["target_pct"] = _pct_only(rule.pct, rule.points, "target")
            elif isinstance(rule, RiskRewardTarget):
                kw["target_rr"] = rule.rr
            elif isinstance(rule, TrailingStop):
                if rule.points is not None:
                    raise _unsupported("trailing_stop in points")
                if rule.atr is not None:
                    kw["trail_atr"] = (rule.atr, rule.length)
                else:
                    kw["trail_pct"] = rule.pct
                kw["trail_activate_pct"] = rule.activate_pct
            elif isinstance(rule, TimeExit):
                kw["time_bars"] = rule.bars
            elif isinstance(rule, IndicatorExit):
                kw["on_signal"] = True
            else:
                raise _unsupported(type(rule).__name__)
        if strategy.required_patterns():
            raise _unsupported("pattern-based stop or target")
        if "stop_level" in strategy.values:
            kw["stop_level"] = True
            labels.insert(0, f"Stop-loss at {strategy.texts['stop_level']} (signal day)")
        return cls(labels=tuple(labels), **kw)


def _unsupported(what: str) -> ServiceError:
    return ServiceError(f"The plan cannot apply this strategy's exit: {what}", 422)


def _no_timeframe(tf: object) -> None:
    if tf is not None:
        raise _unsupported("an ATR level on another timeframe")


def _pct_only(pct: float | None, points: float | None, what: str) -> float:
    if pct is None or points is not None:
        raise _unsupported(f"{what} in points")
    return pct


def _valid(v: float) -> bool:
    return not math.isnan(v) and v > 0


class Tracker:
    """The exit state of one open position (levels, best price, a scheduled next-open exit)."""

    def __init__(  # noqa: PLR0917
        self,
        plan: ExitPlan,
        panel: Panel,
        j: int,
        entry_idx: int,
        entry_price: float,
        signal_idx: int,
    ) -> None:
        self.plan, self.panel, self.j = plan, panel, j
        self.entry_idx, self.entry = entry_idx, entry_price
        self.best = entry_price
        self.trailed = False
        self.sell_open: str | None = None
        self.stop: float | None = None
        self.target: float | None = None
        if plan.stop_level and panel.stop_level is not None:
            lvl = float(panel.stop_level[signal_idx, j])
            self.stop = lvl if _valid(lvl) and lvl < entry_price else None
        elif plan.stop_atr and _valid(a := self._atr(plan.stop_atr[1], signal_idx)):
            self.stop = entry_price - plan.stop_atr[0] * a
        elif plan.stop_pct is not None:
            self.stop = entry_price * (1 - plan.stop_pct / 100)
        if self.stop is not None and self.stop <= 0:
            self.stop = None
        if plan.target_pct is not None:
            self.target = entry_price * (1 + plan.target_pct / 100)
        elif plan.target_atr and _valid(a := self._atr(plan.target_atr[1], signal_idx)):
            self.target = entry_price + plan.target_atr[0] * a
        elif plan.target_rr is not None and self.stop is not None:
            self.target = entry_price + plan.target_rr * (entry_price - self.stop)
        self.stop0 = self.stop

    def _atr(self, length: int, idx: int) -> float:
        return float(self.panel.atr[length][idx, self.j])

    def at_open(self, k: int, o: float) -> tuple[float, str] | None:
        """Exits that fill at session ``k``'s open."""
        if k <= self.entry_idx or math.isnan(o):
            return None
        if self.sell_open:
            return o, self.sell_open
        if self.stop is not None and o <= self.stop:
            return o, self._stop_label(gap=True)
        if self.target is not None and o >= self.target:
            return o, "Target hit (gap up)"
        return None

    def intraday(self, k: int, low: float, high: float) -> tuple[float, str] | None:
        """Stop or target touched during session ``k`` (the stop wins a tie)."""
        if self.stop is not None and not math.isnan(low) and low <= self.stop:
            return self.stop, self._stop_label(gap=False)
        if (
            k > self.entry_idx
            and self.target is not None
            and not math.isnan(high)
            and high >= self.target
        ):
            return self.target, "Target hit"
        return None

    def at_close(self, k: int, high: float) -> None:
        """Trail the stop and schedule a next-open exit, from session ``k``'s close."""
        if math.isnan(high):
            return
        p = self.plan
        self.best = max(self.best, high)
        level: float | None = None
        if p.trail_atr and (_valid(a := self._atr(p.trail_atr[1], k)) and self._trailing_active()):
            level = self.best - p.trail_atr[0] * a
        elif p.trail_pct is not None and self._trailing_active():
            level = self.best * (1 - p.trail_pct / 100)
        if level is not None and level > 0 and (self.stop is None or level > self.stop):
            self.stop = level
            self.trailed = True
        if self.sell_open is None:
            if p.on_signal and bool(self.panel.exit_signal[k, self.j]):  # type: ignore[index]
                self.sell_open = "Trend / rule exit (sell at next open)"
            elif p.time_bars is not None and k - self.entry_idx + 1 >= p.time_bars:
                self.sell_open = f"Time exit after {p.time_bars} sessions"

    def _trailing_active(self) -> bool:
        act = self.plan.trail_activate_pct
        return act is None or (self.best / self.entry - 1) * 100 >= act

    def _stop_label(self, *, gap: bool) -> str:
        base = "Trailing stop" if self.trailed else "Stop-loss"
        return f"{base} (gap down)" if gap else f"{base} hit"


def walk(  # noqa: PLR0917
    plan: ExitPlan,
    panel: Panel,
    j: int,
    fill_idx: int,
    signal_idx: int,
    end_idx: int,
    price: float | None = None,
) -> dict[str, Any]:
    """What buying stock ``j`` on ``fill_idx`` (at ``price``, default its open) would have done
    by ``end_idx``."""
    price = float(panel.open[fill_idx, j]) if price is None else price
    if math.isnan(price):
        return {}
    tr = Tracker(plan, panel, j, fill_idx, price, signal_idx)
    low = panel.low if panel.low is not None else panel.open
    for k in range(fill_idx, end_idx):
        hit = tr.at_open(k, float(panel.open[k, j])) or tr.intraday(
            k, float(low[k, j]), float(panel.high[k, j])
        )
        if hit:
            return {
                "hit": True,
                "date": panel.dates[k],
                "price": hit[0],
                "reason": hit[1],
                "tr": tr,
            }
        tr.at_close(k, float(panel.high[k, j]))
    closes = panel.close[fill_idx:end_idx, j]
    closes = closes[~np.isnan(closes)]
    mark = float(closes[-1]) if len(closes) else price
    return {"hit": False, "date": panel.dates[end_idx - 1], "price": mark, "reason": "", "tr": tr}
