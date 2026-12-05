# Backtest engine

`backtestlab/engine/backtester.py` is a bar-by-bar broker simulation. Correctness comes
first; a vectorised fast path (`engine/vectorised.py`) exists for simple strategies and is
tested to give the same trades.

```bash
backtestlab backtest run rsi_mean_reversion TCS --from 2020-01-01 --explain 3 --csv tcs.csv
backtestlab backtest run sma_crossover --universe NIFTYIT --mode portfolio --max-positions 3 \
    --sizer pct_equity --size pct=33
backtestlab backtest run sma_crossover NIFTY --execute future --lots 1
```

## The loop

At each timestamp, across every symbol:

1. **Open**: pending exits fill, then pending entries (ranked when they compete for slots).
2. **Intrabar**: stops / targets on the signal series. A gap through a level fills at the
   open. Stop and target both inside one bar: `intrabar` decides - `stop_first` (default,
   pessimistic), `target_first`, or `nearest_open`.
3. **Close**: higher timeframes advance, trailing stops update, then expiry / rollover,
   intraday square-off and exit rules; equity is marked; `on_bar` runs on the closed bar.

A signal from bar t never fills before bar t+1's open (`next_open`) or bar t's close
(`same_close`). Indicators and patterns are precomputed and causal; warm-up bars
(`warmup_bars()`) never trade. Tests rewrite all future bars and check nothing decided
earlier changes.

## Orders

`ctx.enter_long(limit=...)`, `ctx.enter_long(stop_entry=..., valid_bars=3)`: LIMIT / STOP
entries fill if a later bar touches the price (at the open if it gaps through).

## Costs (`engine/costs/zerodha.py`, rates in `engine/config/zerodha_charges.yaml`)

Profiles `eq_delivery`, `eq_intraday`, `futures`, `options`: brokerage (flat or % capped),
STT/CTT, exchange transaction charges, SEBI fees, stamp duty, GST, DP charges on delivery
sells, exercise STT on long ITM options at expiry. Rates are versioned by effective date
(each trade uses the rates live on its date). Override with `<DATA_DIR>/zerodha_charges.yaml`
or `--charges-file`. Each charge is rounded to paise per fill.

Equity product (`equity_product`): `auto` charges a same-day round trip as intraday (MIS)
and anything held overnight as delivery (CNC).

Slippage (`none`, `ticks`, `pct`, `atr`, `fixed_bps`) is booked as a cost
(`costs.slippage`); trade prices stay at the reference price and charges are computed on
the slipped price.

## Shorts

`equity_shorts: intraday` (default): a cash-equity short is MIS and squared off at the close
of the session it opened in (on 1D bars: the same bar's close). Refused on 1W / 1M bars.
`overnight` allows carrying it (e.g. SLB); `never` refuses.

## F&O

Lot sizes come from the instrument. Contracts are settled at the close of expiry day:
futures at the contract's close, options at intrinsic value against the underlying close
(0 if out of the money). With `future` execution and `roll_futures` (default) the position
rolls into the next contract at the roll date's close (`ROLLOVER` leg). Margin is a
configurable % of notional (`margin.futures_pct`, `margin.short_option_pct`,
`margin.equity_intraday_short_pct`); entries without enough free capital are skipped.

## Sizing (`engine/sizing/builtin.py`)

`fixed_qty`, `fixed_capital`, `pct_equity` (default for cash, 100%), `fixed_risk` (risk x% of
equity at the stop), `lots` (default for F&O). Quantities are then trimmed to whole lots,
`per_symbol_cap_pct` and free capital including the entry charges.

## Portfolios and parallelism

`mode: portfolio` shares capital across symbols, with `max_positions` and ranking by signal
`strength` or any prepared column (`rank_by`, `rank_ascending`); ties keep symbol order.
`mode: isolated` (default) backtests each symbol with its own capital; `workers: N` runs
them in processes, results in input order.

## Reconciling

`--explain N` prints N seeded-random trades with both fills, each charge and its rate,
gross and net. `--csv` writes every trade with each charge split by leg.
