---
paths:
  - "backtestlab/data/**"
  - "backtestlab/cli/data_cmds.py"
  - "scripts/vendor_history.py"
  - "scripts/fetch_*.py"
  - "data_store/vendor/**"
---
# Historical data: how far back, from where, and how it is checked

## Depth
- **Daily (1D): ask for 2001-01-01 onward** (`--from 2001-01-01`); `data fetch`'s default is
  only 5 years, so always pass `--from`. **2017-01-01 is the floor:** a series that starts after
  the first 2017 session is incomplete unless the instrument listed later (say so, with the
  listing date) or no source has it (say which sources were tried).
- **1H: from 2017-01-01**, Kite only. No free source has trustworthy intraday history that far
  back; don't backfill intraday from Yahoo (60 days of 5m/730 days of 1h, timestamps differ).
- 4H/1W/1M are resampled from 1H/1D, never fetched. No 2H.
- Drop today's bar when the session is still open; never fill gaps by interpolation.

## Sources, in order
1. Kite (`backtestlab data fetch`) — split/bonus-adjusted (`adjustment=vendor`).
2. Yahoo Finance (`scripts/vendor_history.py fetch --source yahoo`) — `close` is split-adjusted,
   not dividend-adjusted (never use `adjclose`): import as `--adjustment vendor`.
3. NSE bhavcopy archives (`--source nse`) — raw, EQ/BE/BZ series: import as `--adjustment raw`
   and back-adjust (`data adjust`) before it sits next to adjusted bars.
Other sources only if the user names them. Don't mix raw and adjusted bars in one series.

## Cross-source validation (every fetch)
- Any series fetched or imported is checked against a *different* source with
  `scripts/vendor_history.py validate` (Kite → Yahoo, then NSE; Yahoo → NSE; NSE → Yahoo). The
  `validate_fetch.sh` hook does this after `data fetch` / `data import` for daily series.
- It compares close-to-close returns (they agree across adjusted and raw data except on
  corporate-action days), trading-day coverage, and price level when both are adjusted the
  same way. Tolerance 1%; reports in `data_store/vendor/validation/`.
- A one-off return mismatch on a split/bonus/demerger day is expected — name the event. Runs of
  mismatches in one year (common in 2003–2008 data) mean the sources disagree: say which years,
  and don't call that stretch verified.
- Known noise: the NSE holiday calendar covers 2020+, so before 2020 Yahoo's Muhurat-session
  rows (e.g. 2017-10-19, 2018-11-07) show as "missing in store"; Yahoo has a one-day shift on
  2025-03-18/19 across stocks. Neither is a Kite defect.
- `NO-REFERENCE` (no second source reachable, e.g. a BSE-only or delisted stock) is not a pass:
  report it as unvalidated.
- Validation reads public market data only; it never sends anything about the user.
