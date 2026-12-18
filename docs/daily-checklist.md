# Daily checklist (Mac Mini, ETF alerts)

Run from the project folder. Everything here is read-only except the login and the optional
"fix" commands. Trading days only: weekends and NSE holidays need nothing.

## Every trading day

| When (IST) | Command | Why |
|---|---|---|
| Morning, before 15:00 | `uv run backtestlab kite login` | The Kite token expires ~06:00. Sign in with password + 2FA. Skip it if you already tapped the 08:45 Telegram link. |
| After login | `uv run backtestlab kite status` | Confirms the session is valid until 06:00 tomorrow. |
| After login | `uv run backtestlab alerts doctor` | One OK / WARN / FAIL list. Everything should be OK. |
| 15:20, after the summary | nothing | The 15:15 Telegram summary is the proof the day worked. No message = run `doctor`. |
| After 16:30 (optional) | `uv run backtestlab schedule list` | Shows each job's last result. `candle_update` (16:05) must be OK, or tomorrow's scan skips every ETF as stale. |

Log in **before 16:00** too: the 16:05 data update needs it, and a missed login means stale data
tomorrow.

## Only when something is wrong

| Symptom | Command |
|---|---|
| `doctor` says API or agents FAIL | `deploy/macos/install.sh` |
| Data warning (stale NIFTYBEES) | `uv run backtestlab schedule run candle_update` (needs login) |
| Want to see recent job results | `uv run backtestlab schedule history` |
| Check Telegram works | `uv run backtestlab alerts telegram-test` (sends one message) |
| Resend the login link | `uv run backtestlab alerts nudge` (sends to Telegram) |
| Scan right now, without sending | `uv run backtestlab alerts scan` |
| Logs | `tail -50 data_store/logs/scheduler.log` and `data_store/logs/api.log` |
| After editing `.env` | `launchctl kickstart -k gui/$(id -u)/com.backtestlab.scheduler` (and `.api`) |

## Once in a while

* Keep the Mac on, awake and logged in (automatic login on, sleep off).
* Add next year's holidays to `backtestlab/data/config/nse_holidays.yaml` before January 2027.
* `invalid token` errors for expired `NIFTY…` option contracts in the scheduler log are normal.
