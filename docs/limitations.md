# Known limitations

Read this before acting on a result. Some of these can flip a conclusion.

## Survivorship bias

- **Universes use today's index membership.** NSE publishes only current constituent lists, so
  "NIFTY 500 in 2016" is today's 500. Stocks that were delisted, merged, or fell out of the index
  are missing, which flatters long-only strategies, mean reversion on losers above all.
- The platform stores **dated snapshots** (`backtestlab universe sync`, `universe import`) and uses
  the latest snapshot on or before a date, but history only starts when *you* started syncing, and
  dates before the first snapshot are flagged as biased. The bundled snapshot is a convenience, not
  a point-in-time database.
- Kite has no candles for **delisted symbols**, so they cannot be added after the fact either.
- Sector / industry labels are today's too.

## Expired options and futures

- **Kite serves no history for expired contracts.** An option backtest over 2022 needs 2022
  contracts' candles, which only exist if you captured them back then or import them from another
  vendor (`backtestlab data import`, the `files` source).
- The scheduler's **daily option-chain capture** (`options_capture`) builds that history from the
  day you start it. It captures the live chain of `SCHEDULE__OPTIONS_UNDERLYINGS` for the nearest
  expiries; it does not backfill and misses any day the stack was down or logged out.
- **Continuous futures** are built from the contracts you fetched (`--continuous`); gaps between
  expiries and roll cost (`roll_cost_bps`) are approximations.
- A strategy trading options only has trades where the contracts' candles are stored.

## Corporate actions

- Kite's historical equity candles are **adjusted by Zerodha for splits and bonuses** on their
  side (`adjustment=vendor`). Dividends are not adjusted, and the adjustment is applied to the
  *whole* history when it happens: a series fetched before a split and topped up after it
  (`data update`) can contain a mix. After a known split / bonus, refetch the symbol with `--force`
  or apply `backtestlab data adjust actions.csv`, which back-adjusts once per action.
- **Imported vendor data** is stored as `raw` unless you say otherwise: do not mix adjusted and
  raw prices in one series.
- Mergers, demergers, rights issues, symbol changes and suspensions are not modelled. A symbol
  change appears as two unrelated series.
- Quantity and price are not adjusted for splits *during* a held position beyond what the
  adjusted candles already imply.

## Data

- **Intraday history depth** is whatever Kite serves for your plan; do not assume 10 years of
  1H or minute bars. Check `backtestlab data ls` after a fetch to see what actually arrived.
- **Kite's 60-minute grid** is session-anchored (09:15 ... 15:15). If Kite changes it, the loader
  raises rather than shifting bars. 4H bars are built here from those 60-minute bars in two
  buckets per session, 09:15-13:15 and 13:15-15:30, so the second is shorter (2h15); the last
  60-minute bar is only 15 minutes long (`h1_last_bar: merge` in `timeframes.yaml` folds it in).
- **Holiday calendar** (`nse_holidays.yaml`) is maintained by hand; verify it each year. A wrong
  calendar shows up as quality-check gaps.
- **Sample data is synthetic.** `backtestlab sample load` exists to try the platform; its numbers
  mean nothing.
- **Index data / benchmarks**: the benchmark comparison reads the index's bars from the store
  (`NSE:NIFTY 50`, ...); fetch them like any symbol, or the comparison has nothing to compare to.

## Simulation

- No market impact, partial fills or liquidity limits, and **slippage defaults to none**
  ([costs.md](costs.md)).
- Signals on a bar fill at the **next bar's open** (or the same bar's close if the strategy asks
  for it), so a strategy that needs the opening auction price differs from live trading.
- Equity shorts are intraday only by default.
- Cost rates are maintained by hand ([costs.md](costs.md)).
- **Overfitting** is the biggest risk of the experiment tooling: optimisation, out-of-sample,
  walk-forward and Monte Carlo reduce it and flag `OVERFIT` / low-sample results, they do not
  remove it. A 95% Wilson interval and a low-confidence flag under 30 trades accompany every
  success rate.

## Operations

- **Daily Kite login is manual.** If nobody logs in, scheduled jobs keep retrying and finally
  record `SKIPPED`; no data is fetched that day. The next successful `candle_update` backfills
  daily and intraday candles; option-chain capture does **not** backfill.
- **SQLite metadata** is a single-writer database on one volume: run one scheduler and one API
  against a data volume, not several hosts sharing a network drive.
- The Docker stack runs Postgres only for results. It is exercised in CI against a live Postgres,
  but the metadata store, candles and sessions stay on the data volume.
- Not financial advice; nothing here places orders.
