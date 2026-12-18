# Morning routine: always get the ETF alerts on Telegram

Trading days only (weekends and NSE holidays need nothing). Takes about two minutes.
Run commands from the project folder. Why it works: the scan needs a valid Kite login and
current daily data, and both are checked below.

## Steps

1. **Mac is on, awake and logged in.** The API and scheduler run as launchd agents inside your
   login session. If the Mac restarted, log in to macOS first.

2. **Log in to Kite (do this every day; the token expires ~06:00 IST).**
   - Easiest: tap/open the Telegram link sent at 08:45, or open
     `http://localhost:8000/kite/login` in the Mac's browser. Sign in with password + 2FA.
   - Or from a terminal:
     ```bash
     uv run backtestlab kite login
     ```
   - You get "Kite login OK" on Telegram when it works. If you log in before 08:45 you get no
     nudge; that is normal.

3. **Confirm the session:**
   ```bash
   uv run backtestlab kite status
   ```
   It must say valid until 06:00 tomorrow.

4. **Run the health check (sends nothing):**
   ```bash
   uv run backtestlab alerts doctor
   ```
   Every line should be OK. Fix any FAIL before the market opens:

   | Line | Fix |
   |---|---|
   | API or Always-on agents FAIL | `deploy/macos/install.sh` |
   | Daily data WARN (stale) | `uv run backtestlab data update --interval day --symbols <your ETFs>` (list: `uv run backtestlab alerts show`) |
   | Telegram not OK | check `LIVE__TELEGRAM_BOT_TOKEN` and `LIVE__TELEGRAM_CHAT_ID` in `.env`, then `uv run backtestlab alerts telegram-test` |

5. **Optional, once in a while: prove Telegram delivers** (sends one message):
   ```bash
   uv run backtestlab alerts telegram-test
   ```

6. **Do nothing else.** The scheduler does the rest.

## What you get on Telegram

| Time (IST) | Message |
|---|---|
| 08:45 | Kite login link, only if you are not logged in yet |
| 14:30 | Second login link, only if still not logged in |
| 15:00 to 15:10, every 5 min | One message per ETF that **newly** triggers (each once a day) |
| 15:15 | Summary, **always sent**: triggered ETFs or "No ETF triggered (34 checked)", skipped ETFs, Nifty filter state |

No 15:15 message on a trading day means something is broken: run step 4.
A day with no trigger messages but a 15:15 summary is a normal quiet day.

## After the close

- Log in before 16:00 as well: the 16:05 data update needs the session, and a missed update makes
  tomorrow's ETFs show as "skipped (stale)".
- Check it ran (optional):
  ```bash
  uv run backtestlab schedule list
  ```
  `candle_update` should show `last: OK`.

## Check today's result yourself

```bash
uv run backtestlab alerts scan
```
Prints, sends nothing. Needs today's login and current data. Add `--notify` to send new
triggers. The saved result (checked count, triggers, errors) is in
`data_store/etf_trend_alerts_scan.json`.

## Known limits

- If you never log in, nothing is scanned: you get a "scan skipped" notice at 15:15.
- Only ETFs that newly trigger are messaged, each once a day. A repeat of the same trigger
  stays silent.
- Alerts are information only; no order is ever placed.
- Add next year's holidays to `backtestlab/data/config/nse_holidays.yaml` before January 2027.
