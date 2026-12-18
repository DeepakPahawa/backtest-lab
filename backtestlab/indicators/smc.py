"""Smart Money Concepts (SMC): market structure, liquidity sweeps, order blocks, premium/discount.

SMC reads a chart as a trail left by large players: they need liquidity (resting stop orders
above highs / below lows) to fill size, they leave footprints (the last opposing candle before a
strong move, a gap the move skipped) and they trade the *discount* half of a range when buying.
This indicator turns that vocabulary into causal, testable columns. Works on any instrument and
timeframe; open/high/low/close only.

Definitions (everything is known only once the named bar has closed)
-------------------------------------------------------------------

* **Swing high / low**: a bar whose high (low) is strictly above (below) the ``swing`` bars
  before it and not below (above) the ``swing`` bars after it. It is *confirmed* ``swing`` bars
  later, and only then does it exist for this indicator (``swing_high`` / ``swing_low`` are
  written on the confirming bar, not on the pivot bar).
* **Break of structure** (BOS) / **change of character** (CHoCH): the first close beyond a
  confirmed, still-unbroken swing level. A bullish break closes above a swing high, a bearish
  one below a swing low. The break is a BOS when it continues the running trend (or is the
  first break seen), a CHoCH when it is against it. ``trend`` is the direction of the last break.
* **Liquidity sweep** (stop hunt): a bar that wicks beyond a confirmed swing level but closes
  back inside it, before any close has broken it. Sweeping a swing *low* is bullish (``+1``:
  sell-side liquidity taken), sweeping a swing *high* is bearish (``-1``).
* **Order block** (OB): on a break, the last opposing candle before the impulse that caused it.
  For a bullish break of swing high ``H`` the impulse starts at the lowest low between ``H`` and
  the break bar; the OB is the last down candle at or before that low. Its zone is the candle's
  high..low (or body with ``ob_body``). With ``require_fvg`` an OB only counts when the
  impulse left a Fair Value Gap (3-candle imbalance), the "displacement" confirmation.
  An OB is active from the break bar until a close beyond its far edge; a *retest* is a bar
  that trades back into it and closes without breaking it.
* **Premium / discount**: ``range_high``/``range_low`` are the latest confirmed swing high and
  low; ``equilibrium`` is their midpoint and ``range_pos`` is where the close sits in the range
  (0 = range low, 1 = range high). Longs are favoured below 0.5 (discount), shorts above.

Output columns (float, aligned to ``bars``; NaN for the first ``warmup_bars`` rows)
------------------------------------------------------------------------------------

==============================  ==========================================================
``swing_high``, ``swing_low``   level of a swing confirmed on this bar, else NaN
``trend``                       ``+1`` / ``-1`` direction of the last structure break, else 0
``bos``, ``choch``              ``+1`` / ``-1`` on the bar of a bullish / bearish break, else 0
``break_level``                 the swing level broken on this bar, else NaN
``sweep``, ``sweep_level``      ``+1`` bullish / ``-1`` bearish liquidity sweep; level swept
``ob``                          ``+1`` / ``-1`` order block formed on this bar, else 0
``ob_top``, ``ob_bottom``       bounds of the OB formed on this bar, else NaN
``ob_bull_top/bottom``          most recent still-active bullish OB (demand), else NaN
``ob_bear_top/bottom``          most recent still-active bearish OB (supply), else NaN
``ob_signal``                   ``+1`` retest of an active bullish OB, ``-1`` bearish; with
                                ``fresh_only`` only an OB's first retest counts
``range_high``, ``range_low``   latest confirmed swing high / low
``equilibrium``, ``range_pos``  range midpoint; close position in the range
==============================  ==========================================================

Every value at bar ``t`` uses bars ``<= t`` only, so a strategy may act on it at the *next*
bar's open. The only Python loops are over swings and order blocks (sparse), never over bars.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pydantic import Field

from backtestlab.core.interfaces import Indicator, Params, param
from backtestlab.core.registry import register_indicator

_OB_COLS = ("ob_bull_top", "ob_bull_bottom", "ob_bear_top", "ob_bear_bottom")


class SmcParams(Params):
    swing: int = param(
        3, ge=1, le=20, step=1, description="Bars each side that define a swing high / low"
    )
    require_fvg: bool = Field(
        default=False, description="Keep only order blocks whose impulse left a Fair Value Gap"
    )
    ob_body: bool = Field(
        default=False, description="Order block zone = candle body (default: full high-low)"
    )
    fresh_only: bool = Field(default=True, description="Signal only on an OB's first retest")
    max_age: int = Field(
        default=0, ge=0, description="Retire an order block after N bars (0 = never)"
    )


def _first_true(mask: np.ndarray, start: int) -> int:
    """Index of the first True in ``mask[start:]`` (absolute), or ``len(mask)`` if none."""
    seg = mask[start:]
    if seg.size == 0:
        return len(mask)
    k = int(seg.argmax())
    return start + k if seg[k] else len(mask)


@register_indicator("smc")
class SmartMoney(Indicator[SmcParams]):
    """Market structure (BOS/CHoCH), liquidity sweeps, order blocks and premium/discount."""

    params_model = SmcParams
    version = "1.0.0"

    def compute(self, bars: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        n = len(bars)
        h, lo, c = (bars[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
        nan = np.full(n, np.nan)

        sh, sl = self._swings(h, lo)
        brk_up_src, brk_up_lvl = np.full(n, -1), nan.copy()  # pivot bar of the swing broken
        brk_dn_src, brk_dn_lvl = np.full(n, -1), nan.copy()
        sweep, sweep_lvl = np.zeros(n), nan.copy()

        with np.errstate(invalid="ignore"):
            for ci in map(int, np.flatnonzero(~np.isnan(sh))):  # newest swing wins a bar
                level, start = sh[ci], ci + 1
                b = _first_true(c > level, start)
                pz = _first_true(h > level, start)
                if b < n:
                    brk_up_src[b], brk_up_lvl[b] = ci - p.swing, level
                if pz < b:  # wicked above, closed back below: buy-side liquidity taken
                    sweep[pz] -= 1
                    sweep_lvl[pz] = level
            for ci in map(int, np.flatnonzero(~np.isnan(sl))):
                level, start = sl[ci], ci + 1
                b = _first_true(c < level, start)
                pz = _first_true(lo < level, start)
                if b < n:
                    brk_dn_src[b], brk_dn_lvl[b] = ci - p.swing, level
                if pz < b:
                    sweep[pz] += 1
                    sweep_lvl[pz] = level

        up, down = brk_up_src >= 0, brk_dn_src >= 0
        direction = up.astype(float) - down.astype(float)  # both on one bar: ambiguous, ignored
        event = direction != 0
        trend = pd.Series(np.where(event, direction, np.nan)).ffill().fillna(0.0).to_numpy()
        prev = np.r_[0.0, trend[:-1]]
        against = event & (prev == -direction)
        bos = np.where(event & ~against, direction, 0.0)
        choch = np.where(against, direction, 0.0)
        break_level = np.where(
            direction > 0, brk_up_lvl, np.where(direction < 0, brk_dn_lvl, np.nan)
        )

        src = np.where(direction > 0, brk_up_src, np.where(direction < 0, brk_dn_src, -1))
        ob = self._order_blocks(bars, direction, src)

        range_high = pd.Series(sh).ffill().to_numpy()
        range_low = pd.Series(sl).ffill().to_numpy()
        with np.errstate(invalid="ignore", divide="ignore"):
            valid = range_high > range_low
            range_high = np.where(valid, range_high, np.nan)
            range_low = np.where(valid, range_low, np.nan)
            span = range_high - range_low
            range_pos = (c - range_low) / span

        frame = pd.DataFrame(
            {
                "swing_high": sh,
                "swing_low": sl,
                "trend": trend,
                "bos": bos,
                "choch": choch,
                "break_level": break_level,
                "sweep": np.clip(sweep, -1, 1),
                "sweep_level": sweep_lvl,
                **ob,
                "range_high": range_high,
                "range_low": range_low,
                "equilibrium": (range_high + range_low) / 2,
                "range_pos": range_pos,
            },
            index=bars.index,
        )
        frame.iloc[: self.warmup_bars] = np.nan
        return frame

    def _swings(self, high: np.ndarray, low: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Swing levels placed on the bar that *confirms* them (``swing`` bars after the pivot)."""
        k = self.params.swing
        hs, ls = pd.Series(high), pd.Series(low)
        with np.errstate(invalid="ignore"):
            pivot_h = hs.shift(k)
            is_h = (pivot_h == hs.rolling(2 * k + 1).max()) & (
                pivot_h > hs.rolling(k).max().shift(k + 1)
            )
            pivot_l = ls.shift(k)
            is_l = (pivot_l == ls.rolling(2 * k + 1).min()) & (
                pivot_l < ls.rolling(k).min().shift(k + 1)
            )
        return (
            np.where(is_h, pivot_h, np.nan).astype(float),
            np.where(is_l, pivot_l, np.nan).astype(float),
        )

    def _order_blocks(
        self, bars: pd.DataFrame, direction: np.ndarray, src_bar: np.ndarray
    ) -> dict[str, np.ndarray]:
        """Order blocks per structure break; ``src_bar`` = pivot bar of the swing broken."""
        p = self.params
        o, h, lo, c = (bars[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
        n = len(c)
        gap_up = np.zeros(n, dtype=bool)  # bullish FVG completes on bar t
        gap_dn = np.zeros(n, dtype=bool)
        if n > 2:
            gap_up[2:] = lo[2:] > h[:-2]
            gap_dn[2:] = h[2:] < lo[:-2]

        out = {k: np.full(n, np.nan) for k in _OB_COLS}
        formed, top_f, bot_f = np.zeros(n), np.full(n, np.nan), np.full(n, np.nan)
        signal = np.zeros(n)

        for b in map(int, np.flatnonzero(direction != 0)[::-1]):  # newest first: it owns the slot
            bull = direction[b] > 0
            src = int(src_bar[b])
            if bull:
                m = src + int(np.argmin(lo[src:b]))  # where the impulse started
                opposing = np.flatnonzero(c[src : m + 1] < o[src : m + 1])
                fvg = gap_up[m + 2 : b + 1].any()
            else:
                m = src + int(np.argmax(h[src:b]))
                opposing = np.flatnonzero(c[src : m + 1] > o[src : m + 1])
                fvg = gap_dn[m + 2 : b + 1].any()
            if p.require_fvg and not fvg:
                continue
            k = src + int(opposing[-1]) if opposing.size else m
            top = max(o[k], c[k]) if p.ob_body else h[k]
            bot = min(o[k], c[k]) if p.ob_body else lo[k]

            stop = n if p.max_age == 0 else min(n, int(b) + p.max_age + 1)
            if bull:  # broken by a close below the zone, retested by a low into it
                end = min(_first_true(c < bot, b + 1), stop)
                touch = np.flatnonzero(lo[b + 1 : end] <= top) + b + 1
                pre = ("ob_bull_top", "ob_bull_bottom")
            else:
                end = min(_first_true(c > top, b + 1), stop)
                touch = np.flatnonzero(h[b + 1 : end] >= bot) + b + 1
                pre = ("ob_bear_top", "ob_bear_bottom")
            span = slice(b, end)
            free = np.isnan(out[pre[0]][span])
            out[pre[0]][span][free] = top
            out[pre[1]][span][free] = bot
            signal[touch[:1] if p.fresh_only else touch] += 1.0 if bull else -1.0
            formed[b], top_f[b], bot_f[b] = (1.0 if bull else -1.0), top, bot

        return {
            "ob": formed,
            "ob_top": top_f,
            "ob_bottom": bot_f,
            **out,
            "ob_signal": np.clip(signal, -1, 1),
        }

    @property
    def warmup_bars(self) -> int:
        return 2 * self.params.swing
