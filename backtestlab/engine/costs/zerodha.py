"""Zerodha cost model: brokerage, STT/CTT, exchange charges, SEBI fees, stamp duty, GST and
DP charges, with rates read from a dated config file (``engine/config/zerodha_charges.yaml``).

Four profiles: ``eq_delivery`` (CNC), ``eq_intraday`` (MIS), ``futures`` and ``options``
(NRML). Every charge is computed per fill and rounded to paise, so a trade's costs can be
recomputed by hand from its two fills::

    turnover   = qty x price
    brokerage  = min(pct% x turnover, max)  |  flat per order
    STT        = stt_buy_pct% / stt_sell_pct% x turnover
    exchange   = txn_pct[exchange]% x turnover
    SEBI       = sebi_per_crore x turnover / 1e7
    stamp      = stamp_buy_pct% x turnover          (buys only)
    DP         = dp_per_sell                        (delivery sells only)
    GST        = gst_pct% x (brokerage + exchange + SEBI + DP)

An expiry settlement leg places no order: only exercise STT (long ITM options) applies.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field

from backtestlab.core.enums import Exchange, OrderSide, Product, Segment
from backtestlab.core.interfaces import CostModel, NoParams, Params
from backtestlab.core.models import CostBreakdown, Fill, Instrument
from backtestlab.core.registry import register_cost_model

DEFAULT_CHARGES = Path(__file__).resolve().parent.parent / "config" / "zerodha_charges.yaml"

ProfileName = Literal["eq_delivery", "eq_intraday", "futures", "options"]
PROFILES: tuple[ProfileName, ...] = ("eq_delivery", "eq_intraday", "futures", "options")


class ChargesError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Profile:
    name: str
    brokerage_pct: float = 0.0
    brokerage_max: float | None = None
    brokerage_flat: float | None = None
    stt_buy_pct: float = 0.0
    stt_sell_pct: float = 0.0
    stt_exercise_pct: float = 0.0
    txn_pct: Mapping[str, float] | None = None
    sebi_per_crore: float = 0.0
    stamp_buy_pct: float = 0.0
    dp_per_sell: float = 0.0

    def txn(self, exchange: Exchange) -> float:
        venue = {Exchange.NFO: "NSE", Exchange.BFO: "BSE"}.get(exchange, exchange.value)
        rates = self.txn_pct or {}
        if venue not in rates:
            raise ChargesError(f"No {self.name} transaction charge for {venue}")
        return float(rates[venue])


@dataclass(frozen=True, slots=True)
class RateVersion:
    effective: date
    note: str
    profiles: Mapping[str, Profile]


@dataclass(frozen=True, slots=True)
class ChargeSchedule:
    """Every dated version of the rates; :meth:`profile` picks the one live on a date."""

    versions: tuple[RateVersion, ...]
    gst_pct: float
    round_to: int

    def version_on(self, on: date) -> RateVersion:
        live = [v for v in self.versions if v.effective <= on]
        if not live:
            raise ChargesError(f"No Zerodha rates effective on {on}")
        return live[-1]

    def profile(self, name: str, on: date) -> Profile:
        return self.version_on(on).profiles[name]


def _merge(base: dict[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out.get(k) or {}, v) if isinstance(v, Mapping) else v
    return out


def _profile(name: str, raw: Mapping[str, Any]) -> Profile:
    known = {
        "brokerage",
        "stt_buy_pct",
        "stt_sell_pct",
        "stt_exercise_pct",
        "txn_pct",
        "sebi_per_crore",
        "stamp_buy_pct",
        "dp_per_sell",
    }
    unknown = set(raw) - known
    if unknown:
        raise ChargesError(f"Unknown keys in profile {name}: {', '.join(sorted(unknown))}")
    b = raw.get("brokerage") or {}
    return Profile(
        name=name,
        brokerage_pct=float(b.get("pct", 0.0)),
        brokerage_max=None if b.get("max") is None else float(b["max"]),
        brokerage_flat=None if b.get("flat") is None else float(b["flat"]),
        stt_buy_pct=float(raw.get("stt_buy_pct", 0.0)),
        stt_sell_pct=float(raw.get("stt_sell_pct", 0.0)),
        stt_exercise_pct=float(raw.get("stt_exercise_pct", 0.0)),
        txn_pct={str(k): float(v) for k, v in (raw.get("txn_pct") or {}).items()},
        sebi_per_crore=float(raw.get("sebi_per_crore", 0.0)),
        stamp_buy_pct=float(raw.get("stamp_buy_pct", 0.0)),
        dp_per_sell=float(raw.get("dp_per_sell", 0.0)),
    )


def parse_schedule(data: Mapping[str, Any]) -> ChargeSchedule:
    raw_versions = data.get("versions")
    if not isinstance(raw_versions, list) or not raw_versions:
        raise ChargesError("Charges file needs a non-empty `versions` list")
    acc: dict[str, dict[str, Any]] = {}
    versions: list[RateVersion] = []
    prev: date | None = None
    for v in raw_versions:
        eff = v.get("from")
        if not isinstance(eff, date):
            eff = date.fromisoformat(str(eff))
        if prev is not None and eff <= prev:
            raise ChargesError("Charge versions must be in increasing `from` order")
        prev = eff
        for name, over in (v.get("profiles") or {}).items():
            if name not in PROFILES:
                raise ChargesError(f"Unknown profile {name!r} (use {', '.join(PROFILES)})")
            acc[name] = _merge(acc.get(name, {}), over or {})
        missing = [p for p in PROFILES if p not in acc]
        if missing:
            raise ChargesError(f"Version {eff} leaves profiles undefined: {', '.join(missing)}")
        versions.append(
            RateVersion(eff, str(v.get("note", "")), {n: _profile(n, r) for n, r in acc.items()})
        )
    return ChargeSchedule(
        tuple(versions), float(data.get("gst_pct", 18.0)), int(data.get("round_to", 2))
    )


@lru_cache(maxsize=8)
def _load(path: str, mtime: float) -> ChargeSchedule:
    return parse_schedule(yaml.safe_load(Path(path).read_text()) or {})


def load_schedule(path: str | Path | None = None) -> ChargeSchedule:
    p = Path(path) if path else DEFAULT_CHARGES
    if not p.exists():
        raise ChargesError(f"Charges file {p} not found")
    return _load(str(p.resolve()), p.stat().st_mtime)


def profile_for(instrument: Instrument, product: Product | None) -> ProfileName:
    if instrument.segment is Segment.FUTURES:
        return "futures"
    if instrument.segment is Segment.OPTIONS:
        return "options"
    if instrument.segment is Segment.INDEX:
        raise ChargesError(f"{instrument.key} is an index and cannot be traded")
    return "eq_intraday" if product is Product.MIS else "eq_delivery"


class ZerodhaParams(Params):
    charges_file: str | None = Field(
        default=None, description="Charges YAML (default: the bundled zerodha_charges.yaml)"
    )
    profile: Literal["auto", "eq_delivery", "eq_intraday", "futures", "options"] = Field(
        default="auto", description="Force one profile (auto: from segment and product)"
    )


@register_cost_model("zerodha")
class ZerodhaCosts(CostModel[ZerodhaParams]):
    """Zerodha brokerage + statutory charges, from a dated rates file (EQ delivery /
    intraday, futures, options)."""

    params_model = ZerodhaParams

    @cached_property
    def schedule(self) -> ChargeSchedule:
        """Loaded once per model instance (a run), not re-stat'ed on every fill."""
        return load_schedule(self.params.charges_file)

    def profile(self, instrument: Instrument, product: Product | None, on: date) -> Profile:
        name = self.params.profile
        if name == "auto":
            name = profile_for(instrument, product)
        return self.schedule.profile(name, on)

    def costs(
        self,
        fill: Fill,
        instrument: Instrument,
        *,
        is_entry: bool,
        product: Product | None = None,
        settlement: bool = False,
    ) -> CostBreakdown:
        sched = self.schedule
        prof = self.profile(instrument, product, fill.timestamp.date())
        r = sched.round_to
        turnover = fill.turnover
        if settlement:
            stt = 0.0
            if fill.side is OrderSide.SELL and prof.stt_exercise_pct:
                stt = turnover * prof.stt_exercise_pct / 100.0
            return CostBreakdown(stt=round(stt, r))
        buy = fill.side is OrderSide.BUY
        if prof.brokerage_flat is not None:
            brokerage = prof.brokerage_flat
        else:
            brokerage = turnover * prof.brokerage_pct / 100.0
            if prof.brokerage_max is not None:
                brokerage = min(brokerage, prof.brokerage_max)
        stt = turnover * (prof.stt_buy_pct if buy else prof.stt_sell_pct) / 100.0
        txn = turnover * prof.txn(instrument.exchange) / 100.0
        sebi = turnover * prof.sebi_per_crore / 1e7
        stamp = turnover * prof.stamp_buy_pct / 100.0 if buy else 0.0
        dp = prof.dp_per_sell if not buy else 0.0
        brokerage, txn, sebi, dp = (round(x, r) for x in (brokerage, txn, sebi, dp))
        gst = (brokerage + txn + sebi + dp) * sched.gst_pct / 100.0
        return CostBreakdown(
            brokerage=brokerage,
            stt=round(stt, r),
            exchange_txn=txn,
            sebi=sebi,
            stamp_duty=round(stamp, r),
            gst=round(gst, r),
            dp_charges=dp,
        )


@register_cost_model("none")
class NoCosts(CostModel[NoParams]):
    """No charges at all (for comparing gross results)."""

    def costs(
        self,
        fill: Fill,
        instrument: Instrument,
        *,
        is_entry: bool,
        product: Product | None = None,
        settlement: bool = False,
    ) -> CostBreakdown:
        return CostBreakdown()


__all__ = [
    "DEFAULT_CHARGES",
    "ChargeSchedule",
    "ChargesError",
    "NoCosts",
    "Profile",
    "ZerodhaCosts",
    "load_schedule",
    "parse_schedule",
    "profile_for",
]
