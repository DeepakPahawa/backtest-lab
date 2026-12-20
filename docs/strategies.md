# Strategies

A strategy is **one file**: a Python class or a YAML rule file in `backtestlab/strategies/`
(or in `PLUGINS_DIR`). Both are discovered automatically, show up in `strategy list` and run
straight away.

```bash
backtestlab strategy list                       # every strategy, kind, timeframes, execution
backtestlab strategy show rsi_ema_pullback      # params + optimisation ranges, rules, exits
backtestlab strategy new my_strategy            # scaffold .py + test + run config
backtestlab strategy new my_rules --rules       # scaffold a YAML rule strategy instead
backtestlab strategy validate path/to/rule.yaml # check a YAML file without running it
backtestlab strategy run rsi_ema_pullback RELIANCE --from 2023-01-01
backtestlab strategy run sma_crossover RELIANCE --tf D1 --set fast=10 --set slow=40
backtestlab strategy run sma_crossover NIFTY --execute option --strike ATM --expiry weekly
backtestlab strategy run --config configs/my_strategy.yaml
```

`strategy run` is a quick run: signals at a bar's close fill at the next bar's open, there are
no costs or slippage, and equity starts at `--capital` (default 10 lakh). It prints the summary
(trades, win rate, P&L, return, max drawdown, exit reasons) and the trades; `--json` for
machine output.

## Shipped strategies

| Name | Kind | Idea |
|---|---|---|
| `sma_crossover` | py | Fast/slow SMA or EMA crossover; optional shorts and ATR stop |
| `rsi_mean_reversion` | py | RSI crosses back above oversold (above a 200 SMA); exit on RSI recovery, ATR stop, time |
| `price_vs_vwap` | py | 1H/4H close crossing session VWAP, in the direction of the D1 anchored VWAP; flat by end of day |
| `mtf_trend_pullback` | py | W1 close above EMA + D1 RSI pullback + 4H EMA reclaim; ATR stop, 2R target, time exit |
| `pattern_breakout` | py | Double bottom / inverse H&S breakout; stop at invalidation, target the measured move |
| `sma_crossover_future` | py | `sma_crossover` signals executed in the near-month future |
| `sma_crossover_option` | py | `sma_crossover` signals executed by buying the ATM weekly CE / PE |
| `etf_trend` | yaml | **ETF Trend**: EMA 9/26 cross up + RSI > 50, sell when EMA 9 crosses back below 26 (was `etf_ema_rsi_trend`) |
| `etf_income` | yaml | **ETF Income**: same entry, sell at `target_pct` (default 5%), no stop. One strategy for every +N% variant; `ema_rsi_cross`, `etf_ema_rsi_5pct` and `etf_ema_rsi_nifty_sma` are aliases of it |
| `stock_trend_income` | yaml | **Stock Trend Income**: close above the prior 55-day high on 1.5x volume inside an SMA 50/200 uptrend with positive 6M momentum; liquidity floor, ATR stop, ATR trailing stop, exit under EMA 50 |
| `stock_fvg_retest` | yaml | **Stock FVG Retest**: any dip into an unfilled bullish Fair Value Gap above EMA 100, bought at the next open; ATR stop, 2R target |
| `stock_fvg_green_retest` | yaml | **Stock FVG Green Retest**: `stock_fvg_retest` with the FVG indicator's `green_candles` option on: all three candles of the gap must close above their open, so a gap with any red candle never exists and never signals |
| `stock_fvg_confirm` | yaml | **Stock FVG Confirm** (Model A): first dip into a *quality* bullish FVG (daily; displacement, body share, break of structure) that closes back above the gap's 50% line; buy next open, stop under the gap, 2R target, 60-day time exit |
| `stock_fvg_limit` | yaml | **Stock FVG Limit** (Model B): a limit buy at the 50% line of a new quality bullish FVG, working `limit_bars` sessions; same exits as Model A, so the two compare entries only |
| `rsi_ema_pullback` | yaml | 4H RSI crossing up from oversold while D1 EMA50 > EMA200 |
| `any_instrument_trend` | yaml | Close-only D1 rule (EMA50 > EMA200, RSI crossing back up through 40); no volume/ATR, so it runs on stocks, indices, ETFs and NAV-only series. Pass several symbols to run a set: `strategy run any_instrument_trend RELIANCE NIFTYBEES "NIFTY 50"` |
| `any_rsi_divergence` | yaml | **RSI Divergence**: a confirmed bullish RSI divergence (price lower low, RSI higher low; swing lows known `pivot_right` bars later), bought on a close above the prior high within `confirm_bars`; optional hidden divergence above EMA 100; ATR stop, R target, RSI > 70 exit, 40-bar time exit. Stocks and ETFs. Walk-forward 2010-2026: thin edge on NIFTY 50 (OOS PF ~1.1), none on NEXT 50 or ETFs; better used as a filter (below) |
| `any_ema_vp_cross` | yaml | **EMA Cross + Volume Profile**: EMA 9/26 cross up whose setup (the `setup_bars` up to the cross) has a confirmed bullish RSI divergence (`use_div`), its low inside last month's Volume Profile value area (`use_vp`) and a bar with volume >= `vol_mult` x average; sell on the cross back down or the ATR stop. Its own page, *EMA Cross + Volume*, runs it on any stock or ETF and lists every cross with each check |

Timeframes are 1H, 4H, 1D, 1W and 1M (`H1`, `H4`, `D1`, `W1`, `MN1` also parse). There is no
2H timeframe, so the VWAP strategy runs on 1H or 4H.

## Python strategies

```python
from collections.abc import Sequence

from backtestlab.sdk import (
    AtrStop,
    ExitRule,
    IndicatorRequirement,
    Params,
    RiskRewardTarget,
    Signal,
    Strategy,
    StrategyContext,
    TimeExit,
    Timeframe,
    param,
    register_strategy,
)


class MyParams(Params):
    length: int = param(20, ge=2, le=200, step=5, description="EMA length")
    atr_stop: float = param(2.0, ge=0.5, le=6, step=0.5)


@register_strategy("my_strategy")
class MyStrategy(Strategy[MyParams]):
    """One line shown by `backtestlab strategy list`."""

    params_model = MyParams

    def primary_timeframe(self):
        return Timeframe.H4  # omit: the run's --tf

    def required_timeframes(self):
        return (Timeframe.D1,)  # confirm timeframes

    def required_indicators(self) -> tuple[IndicatorRequirement, ...]:
        return (
            IndicatorRequirement("ema", {"length": self.params.length}, alias="ema"),
            IndicatorRequirement("rsi", {"length": 14}, alias="rsi", timeframe=Timeframe.D1),
        )

    def exits(self) -> tuple[ExitRule, ...]:
        return (AtrStop(self.params.atr_stop), RiskRewardTarget(2.0), TimeExit(20))

    def on_bar(self, ctx: StrategyContext) -> Sequence[Signal]:
        if (
            ctx.is_flat
            and ctx.close > ctx.indicator("ema")
            and ctx.indicator("rsi", Timeframe.D1) < 40
        ):
            return [ctx.enter_long("pullback in uptrend")]
        return []
```

### Lifecycle

1. `prepare_frames(frames)` once (default calls `prepare(frames.primary)`): add vectorised,
   causal feature columns. `frames[Timeframe.D1]` is the daily frame; `frames.align(series,
   Timeframe.D1)` puts a daily series on the primary index using only fully closed days.
2. `on_init(ctx)` once.
3. `on_bar(ctx)` at the close of every bar after `warmup_bars()`; return signals.
4. `on_trade_closed(ctx, trade)` after each round trip.

### Params

Params are a frozen pydantic model (unknown keys rejected). `param(default, ge=, le=, step=)`
or `param(default, choices=(...))` marks a param as optimisable; `Params.search_space()`
returns the grid (`low` / `high` narrow it inside the validation bounds). `--set key=value`
overrides any param on the command line.

### The context

| | |
|---|---|
| `ctx.bar` / `ctx.close` | the current primary bar (a `BarView`: `ctx.bar["col"]`, `ctx.bar.value("close", 1)`) |
| `ctx.history(n, tf=None)` | the last `n` closed bars of any declared timeframe |
| `ctx.indicator(col, tf=None, ago=0)` | a declared indicator, on the primary or a confirm timeframe (last closed bar) |
| `ctx.data(tf)` | a confirm timeframe's bars up to its last closed bar |
| `ctx.patterns(name=None, timeframe=, within=, direction=)` | pattern events confirmed so far; `ctx.last_pattern(...)` |
| `ctx.position`, `ctx.open_position`, `ctx.is_flat/is_long/is_short` | signed quantity; the open `Position` (entry, stop, target, bars held) |
| `ctx.equity`, `ctx.trades` | marked-to-market equity; closed trades so far |
| `ctx.instrument` | instrument metadata (segment, lot size, tick size, sector, industry...) |
| `ctx.enter_long(reason, stop_loss=, target=)`, `ctx.enter_short(...)`, `ctx.exit(reason)` | build signals |
| `ctx.state` | scratch dict that persists between bars |

Declare `required_patterns()` (`PatternRequirement("double_bottom", timeframe=Timeframe.D1)`)
to have the engine run detectors up front; an event becomes visible only from the primary bar
whose close is at or after the close of the bar that confirmed it.

### Exit helpers (`backtestlab.core.exits`)

| Rule | Does |
|---|---|
| `FixedStop(pct=  \| points=)` | stop a fixed distance from the entry |
| `AtrStop(multiple, length=14, timeframe=None)` | stop `multiple` x ATR of the signal bar |
| `FixedTarget(pct= \| points=)`, `AtrTarget(multiple)` | target a fixed / ATR distance away |
| `RiskRewardTarget(rr)` | target `rr` times the stop distance |
| `TrailingStop(pct= \| points= \| atr=, activate_pct=None)` | trails the best price, only tightens |
| `TimeExit(bars)` | exit after `bars` bars held |
| `IndicatorExit(lambda ctx, pos: ..., label)` | exit when the condition holds at a close |
| `EndOfDayExit(at=None)` | intraday only: flat at the session's last bar (or by `at`) |

Levels carried by the entry signal win; rules fill in what is missing, stops before targets.
Each bar, stops / targets are checked against the bar's range (a gap fills at the open; stop
wins when both are inside one bar). Close-of-bar exits fill at the next open, end-of-day and
expiry at the close.

## YAML rule strategies

```yaml
name: rsi_ema_pullback          # defaults to the file name
description: One line for `strategy list`.
timeframe: H4
confirm_timeframes: [D1]
params:
  rsi_len: {default: 14, min: 5, max: 30, step: 1, description: RSI length}
  oversold: 30
entry_long:
  all:
    - "EMA(50, close)[D1] > EMA(200, close)[D1]"
    - "crossover(RSI(rsi_len, close), oversold)"
entry_short: ...                # optional
exit_long: "RSI(rsi_len) > 70"  # optional indicator exit (exit_short too)
exit:
  stop_loss: { atr: 2.0 }       # or {pct: 2} / {points: 10} / {pattern: invalidation}
                                # or {level: "FVG(...).bull_bottom - ATR(14)"} (signal-bar price)
  target:   { rr: 2.0 }         # or {pct} / {points} / {atr} / {pattern: target}
  trailing_stop: { atr: 3 }     # or {pct} / {points}, optional activate_pct
  time_exit_bars: 20
  end_of_day: true              # or "15:15"
patterns: { double_bottom: { tolerance_pct: 3 } }   # detector params, optional
entry_limit: "FVG(mitigation=full).bull_mid"   # optional: limit buy at this price (long only)
entry_limit_bars: 10            # sessions it works from the next bar (number or param name)
execution: same                 # or future / option / {type: option, strike: ATM}
```

`entry_limit` and `stop_loss: {level}` are price expressions read on the signal bar's close. A
limit buy fills at the open if the bar opens at or below the limit, else at the limit if the low
trades below it (a bare touch is not a fill), else it keeps working until `entry_limit_bars` run out. A bar where the value is NaN
gives no entry / no stop. The Stock Trend Plan applies both; it skips a buy whose fill would be at
or below the level stop (the setup already failed), and the ETF Trend Plan refuses them (422).

A condition is a string, or an `all:` / `any:` / `not:` block, nested freely.

### Expressions

Parsed by a small recursive-descent parser into an AST and evaluated with pandas; nothing is
ever `eval`-ed, and only the names below exist.

- **Prices**: `open high low close volume oi hl2 hlc3 ohlc4`; `true` / `false`; your params.
- **Indicators**: any registered indicator, case-insensitive: `EMA(50, close)`, `RSI(14)`,
  `ATR(14)`, `VWAP(anchor=month)`, `SMA(length=200, source=hl2)`. Numbers fill numeric params
  in order, a price name sets `source`, `key=value` sets anything. `.col` picks one output of a
  multi-output indicator: `VWAP(anchor=month, bands=1).upper_1`.
- **Timeframe**: `x[D1]` evaluates `x` on daily bars and uses the last fully closed day.
- **Bars ago**: `x[1]` is the previous bar (`x[0]` = now); `x[D1][1]` / `x[1][D1]` combine.
- **Operators**: `+ - * /`, `< <= > >= == !=`, `and or not` (`&& || !` too), parentheses.
- **Functions**: `crossover(a, b)`, `crossunder(a, b)`, `cross(a, b)`, `above`, `below`,
  `rising(a, n=1)`, `falling(a, n=1)`, `highest(a, n)`, `lowest(a, n)`, `average(a, n)`, `change(a, n=1)`,
  `pct_change(a, n=1)`, `slope(a, n=1)`, `prev(a, n=1)`, `abs`, `min`, `max`,
  `between(a, lo, hi)`.
- **Patterns**: `pattern(double_bottom, within=0, direction=long)` is true on the bar a pattern
  is confirmed (or up to `within` bars later); `pattern_target(name)`, `pattern_stop(name)`,
  `pattern_level(name)` give the latest event's levels.

Comparisons involving NaN (indicator warm-up) are false, so nothing fires early. Errors point
at the problem:

```
rsi_ema_pullback.yaml: entry_long: Unknown timeframe 'H2'. Valid: 1min, ..., 1H, 4H, 1D, 1W, 1M
    EMA(50)[H2] > close
           ^
```

## Entry filters (reuse a condition with any strategy)

A filter is one rule expression ANDed into a strategy's buy signal. Two ways to use one:

**In the app** (ETF / Stock Trend Plan, *Entry filters* under the strategy): tick any of the
filters below and set *within N bars*. The chosen strategy's buy signal then counts only on bars
where every ticked filter is true; its exits are unchanged. The catalogue is
`services/trend_filters.py` (add a filter there and it shows on both pages).

| Filter | Rule (`{within}` = the bars you set) |
|---|---|
| Bullish RSI divergence | `RSI_DIV().bull_age <= {within}` |
| Hidden bullish RSI divergence | `RSI_DIV().hidden_bull_age <= {within}` |
| Any bullish RSI divergence | `RSI_DIV().bull_age <= {within} or RSI_DIV().hidden_bull_age <= {within}` |
| No bearish RSI divergence | `not (RSI_DIV().bear_age <= {within})` |
| Above EMA 200 | `close > EMA(200, close)` (ignores N) |
| EMA 9 above EMA 26 | `EMA(9, close) > EMA(26, close)` (ignores N) |
| RSI above | `RSI(14, close) > level`: you type the level (ignores N) |
| EMA 50/200 uptrend | `close > EMA(50, close) and EMA(50, close) > EMA(200, close)` (ignores N) |
| Pullback to Volume Profile value | `lowest(low, {span}) <= VOLUME_PROFILE().poc and close > VOLUME_PROFILE().val` |
| Volume Profile VAL reclaim | `lowest(low, {span}) < VOLUME_PROFILE().val and close > VOLUME_PROFILE().val` |
| Below Volume Profile VAH | `close <= VOLUME_PROFILE().vah` (ignores N) |
| Volume surge | `highest(volume / average(volume, 20)[1], {span}) >= 1.5` |

`{span}` is N + 1 (the bars from N bars ago up to now). `VOLUME_PROFILE()` is the previous
*completed* period's profile (a month on daily bars). A market filter (NIFTY above its average)
needs another instrument, which a rule cannot read, so it is not a filter.

**In a YAML strategy**: add the same expression to `entry_long` (or use it in `exit_long`, e.g.
sell on `RSI_DIV().bear == 1`). `RSI_DIV(...)` takes `rsi_len`, `pivot_left`, `pivot_right`,
`min_gap`, `max_gap`, `min_rsi_diff`, `os_level`, `ob_level`; its columns are `bull`,
`hidden_bull`, `bear`, `hidden_bear` (1 on the confirmation bar), the matching `*_age` (bars
since), and `bull_low` / `hidden_bull_low` / `bear_high` / `hidden_bear_high`. Exact rules:
`indicators/rsi_divergence.py`.

```yaml
entry_long:
  all:
    - "crossover(EMA(9, close), EMA(26, close))"
    - "RSI_DIV().bull_age <= 10"            # only after a bullish divergence
exit_long: "RSI_DIV().bear == 1"            # or sell on a bearish one
```

## Execution: what gets traded

Strategies generate signals on a *signal series* (the bars they run on). An execution mapper
decides what is traded, so any strategy runs on any segment without code changes:

| `execution` | Trades |
|---|---|
| `same` (default) | the signal instrument itself |
| `future` / `{type: future, which: near\|next\|far, roll_days_before_expiry: 0, lots: 1}` | the future live on the entry date |
| `option` / `{type: option, strike: ATM\|ATM+N\|ATM-N, expiry: weekly\|monthly, expiry_offset: 0, option_side: buy\|sell, lots: 1}` | an option picked on the entry date: buying CE on long / PE on short, or selling PE on long / CE on short |

Set it per strategy (`default_execution = {...}` in Python, `execution:` in YAML) or per run
(`--execute option --strike ATM+1 --expiry monthly --lots 2`). Contracts come from the stored
instrument master, prices from the contract's stored bars (fetch them first). Stops, targets
and every other exit are evaluated on the signal series; a stop/target exit on a derivative is
priced at the contract's close of that bar. Positions are closed at expiry.

## Scaffolding

`backtestlab strategy new NAME` writes, in a source checkout:

- `backtestlab/strategies/NAME.py` (or `NAME.yaml` with `--rules`),
- `backtestlab/tests/strategies/test_NAME.py`, a smoke test that runs it on synthetic bars,
- `configs/NAME.yaml`, a run config for `strategy run --config`.

With `PLUGINS_DIR` set (or `--dir DIR`) the strategy goes there and the test into
`DIR/tests/`. `backtestlab.sdk.testing.synthetic_frames(primary, confirm)` builds Kite-shaped
bars on real NSE sessions for your own tests.

## Strategy pages (one page per strategy)

Sidebar group **Strategies**: one page per saved daily strategy (`frontend/src/shell/strategyPages.ts`
lists them; `services/strategy_pages.py` runs them). The strategy is fixed by the page; parameters,
period, entry filters, fund rules and instruments (ETFs or NIFTY 500 stocks, toggled on the page)
stay yours. Each page saves its **last run per universe** (request, summary, income, equity and every
trade) in `DATA_DIR/strategy_pages/<strategy>__<etf|stock>.json` and shows it on open with the time
it was saved; Run recalculates and replaces it. To add a page, add one entry to `strategyPages.ts`.
