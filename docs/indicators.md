# Indicators

Built in: `sma`, `ema`, `rsi`, `vwap`, `atr`, `fvg` (Fair Value Gap with optional displacement / body-share / break-of-structure filters,
50% line `bull_mid` and first-retest flag `bull_fresh`; exact rules in the docstring of
`indicators/fvg.py`), `rsi_div` (regular / hidden RSI divergence between consecutive fractal swing
points, stamped on the bar the second swing is confirmed; `indicators/rsi_divergence.py`, used by
the entry filters in [strategies.md](strategies.md#entry-filters-reuse-a-condition-with-any-strategy)).
List them with their params:

```bash
backtestlab indicators list
backtestlab indicators compute RELIANCE H4 RSI --length 14 --source hlc3
backtestlab indicators compute RELIANCE 1D VWAP --anchor quarter --bands 1,2,3
```

Any param is an option on `compute` (`--name value` or `--name=value`; lists are
comma-separated). Values are validated by the indicator's params model.

## The contract

An indicator is a class in `backtestlab/indicators/` (or `PLUGINS_DIR`) that

- subclasses `Indicator[P]` and is registered with `@register_indicator("name")`;
- has a pydantic `params_model` (frozen, unknown keys rejected). Inherit `SourcedParams` to
  get `source: open|high|low|close|hl2|hlc3|ohlc4` (default `close`); read it with
  `price_series(bars, self.params.source)`;
- implements `compute(bars) -> pd.Series | pd.DataFrame`, **vectorised** and **causal**
  (bar t uses only bars <= t), aligned to `bars.index`, NaN during warm-up. A DataFrame
  output becomes columns `{alias}_{column}` when a strategy requests it;
- exposes the `warmup_bars` **property**: how many leading values are NaN.

Moving averages to build on live in `backtestlab.indicators.smoothing`: `sma`, `ema`
(alpha 2/(n+1)) and `rma` (Wilder, alpha 1/n). `ema` and `rma` are seeded with the SMA of the
first `length` values (TA-Lib / TradingView behaviour), so the first output never depends on
how much earlier history happened to be loaded.

## How to add an indicator

This is the whole of `backtestlab/indicators/atr.py` (imports omitted):

```python
class AtrParams(Params):  # no `source`: true range is defined on high/low/close
    length: int = Field(default=14, ge=1, description="Wilder smoothing length")


@register_indicator("atr")
class ATR(Indicator[AtrParams]):
    """Wilder's Average True Range: RMA of max(high-low, |high-prev close|, |low-prev close|)."""

    params_model = AtrParams

    def compute(self, bars: pd.DataFrame) -> pd.Series:
        high, low, close = (bars[c].to_numpy(dtype=float) for c in ("high", "low", "close"))
        prev = np.r_[np.nan, close[:-1]]  # bar 0 has no previous close: TR undefined
        tr = np.fmax(high - low, np.fmax(np.abs(high - prev), np.abs(low - prev)))
        tr[0] = np.nan
        return pd.Series(rma(tr, self.params.length), index=bars.index, name="atr")

    @property
    def warmup_bars(self) -> int:
        return self.params.length
```

Drop the file in `backtestlab/indicators/` and it is discovered: `indicators list` shows it,
`indicators compute ... ATR --length 20` runs it, and strategies can request it with
`IndicatorRequirement("atr", {"length": 20})`. Nothing in the engine changes. For a
multi-output indicator (MACD, Bollinger, Supertrend) return a DataFrame, e.g.
`pd.DataFrame({"macd": ..., "signal": ..., "hist": ...}, index=bars.index)`.

Then add a test in `backtestlab/tests/indicators/`: compare against TA-Lib (a dev dependency;
`talib.ATR(h, l, c, timeperiod=n)` etc.) within `1e-6`, as `test_reference.py` does, or
against a small hand-computed fixture when TA-Lib has no equivalent (see `test_vwap.py`).
Bump `version` on the class whenever its output changes, so cached values are not reused.

## VWAP: which anchor applies per timeframe

| Timeframe | `anchor=auto` | Allowed anchors |
|-----------|---------------|-----------------|
| 1H, 4H    | `session`     | session, week, month, quarter, year, custom_date |
| 1D        | `month`       | week, month, quarter, year, custom_date |
| 1W        | `quarter`     | month, quarter, year, custom_date |
| 1M        | `year`        | quarter, year, custom_date |

- Intraday VWAP resets on the first bar of each trading session. 4H bars are built from
  Kite's 60minute bars and keep the session's real volume.
- On 1D/1W/1M a session VWAP would equal each bar's own typical price, so those use an
  **anchored** VWAP. An anchor no longer than one bar is rejected with an error.
- Bars belong to the week (Mon-Sun), month, quarter or year containing their start.
  `custom_date` (with `--anchor-date 2024-06-04`) accumulates from that date and never resets.
- Default source is `hlc3`. `--bands 1,2,3` adds `upper_k`/`lower_k` at
  `vwap +/- k * sd` (volume-weighted standard deviation since the anchor).
- No volume since the anchor (e.g. indices on Kite) gives NaN.

## RSI levels and signal helpers

`RSI` params carry optional `overbought` (70) / `oversold` (30) levels used by its helpers
`overbought(rsi)`, `oversold(rsi)`, `exits_oversold(rsi)` and `exits_overbought(rsi)`.

`backtestlab.indicators.signals` has generic, vectorised helpers. `b` may be a Series or a
constant; NaN never fires:

```python
from backtestlab.indicators.signals import above, below, crossover, crossunder, rising, slope

crossover(fast, slow)  # True on the bar fast goes from <= slow to > slow
crossunder(rsi, 70)
above(close, ema200)
below(close, vwap)
slope(ema, 5)  # (ema[t] - ema[t-5]) / 5
rising(ema, 3)  # rose on each of the last 3 bars (also: falling)
```

## Cache

`IndicatorCache` (`backtestlab.indicators.cache`) keys outputs by
`(symbol, timeframe, indicator, params hash)`; the hash covers the indicator's name, version
and params. Each entry also stores a fingerprint of its input bars, so changed or extended
data is recomputed rather than served stale. Symbol and timeframe come from
`bars.attrs` (set by `SeriesLoader`). Pass one to `MultiTimeframeFeed(..., cache=cache)` or
`compute_indicators(frame, reqs, cache)` to share work across strategies and sweeps.

## Volume Profile: POC and value area

`volume_profile` gives, on every bar, the **previous completed** period's `poc` (price row with
the most volume), `vah` and `val` (value area high / low, `value_area_pct` = 70% of the volume
around the POC). Params: `period` (`auto` = day intraday, month on 1D, quarter on 1W, year on
1M), `rows` (24), `value_area_pct` (70). Each bar's volume is spread over its own high-low
range, so intraday bars give a far more accurate profile than daily ones. The first two periods
of the input are NaN (the first may be partial). Rules in `indicators/volume_profile.py`.

```bash
backtestlab indicators compute NIFTYBEES 1H VOLUME_PROFILE --period day --rows 40
```

The **Volume Profile** page in the React app (`/volume-profile`, API `GET /volume-profile`)
shows the profiles of the last N days / weeks / months of one symbol, each built from the
finest stored bars that cover all its days (5min, then 1H, then 1D), and the latest complete
period's levels against the last close. Rules in `services/volume_profile.py`.
