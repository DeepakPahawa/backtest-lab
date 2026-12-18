# ETF Trend Plan alerts (Telegram)

Every NSE trading day the scheduler checks the ETFs you chose against the ETF Trend Plan entry
rule (EMA 9/26 cross-up, RSI(14) > 50, Nifty above its 50-day SMA) using live Kite quotes, and
messages the ones that trigger. **Read-only: it never places an order.**

## A day with it

| When (IST, trading days only) | What happens |
|---|---|
| 08:45 | Not logged in yet (the token expires ~06:00): Telegram sends **a login link** |
| 08:45, same moment | With a localhost `LIVE__PUBLIC_URL`, **Zerodha's login page also opens by itself** in the Mac's browser (`SCHEDULE__TREND_OPEN_BROWSER=false` turns that off): just sign in |
| you tap it | Zerodha's page opens, you sign in (password + 2FA). Kite redirects back to your Mac Mini, which caches the day's token, sends "Kite login OK" and **scans at once** (inside market hours) |
| 14:30 | Another login link, only if you still are not logged in |
| 15:00 to 15:10, every 5 min | Scans your ETFs on today's still-forming candle. Only ETFs that **newly** triggered are messaged, each once a day |
| 15:15 | Summary of the window: every ETF that triggered (or "No ETF triggered"), skipped ETFs, Nifty filter state. Provisional: the last 15 minutes can still change the close. If you are not logged in, you get a "scan skipped" notice and it is retried |

All times are settings (`SCHEDULE__TREND_SCAN_FROM / _UNTIL / _MINUTES`, `SCHEDULE__TREND_FINAL_TIME`).
Set the summary time to 15:30 or later and it is labelled **confirmed** (a buy would fill at the
**next** session's open) instead of provisional.

One login a day. A scan that finds no session does nothing and is retried, so the first scan after
your tap runs on its own even if the immediate one was missed.

Weekends and NSE holidays are skipped (BSE equity holidays are the same days). **The holiday
list is `backtestlab/data/config/nse_holidays.yaml`; it must hold the year**, or holidays count as
trading days and you get nudges on them. The Watch alerts page warns when the year is missing.

## The Watch alerts page

Sidebar -> Alerts -> **Watch alerts**. Pick the ETFs for the ETF Trend Plan; every click saves
the list and the next scan uses it (no restart). The page also shows whether the alert job is on,
whether Kite is logged in, the last scan's triggers, and a **Scan now** button (needs the login,
sends nothing). Stocks and Debt tabs are placeholders for later alert kinds.

## Setup

1. Telegram: create a bot with @BotFather, send it any message, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` to read your `chat.id`.
2. `.env` (the example is in `.env.example`):

   ```
   SCHEDULE__TREND_ALERTS=true
   LIVE__TELEGRAM_BOT_TOKEN=<token>
   LIVE__TELEGRAM_CHAT_ID=<chat id>
   LIVE__PUBLIC_URL=https://<address your phone can reach>
   ```

3. **Simplest: log in on the Mac itself (localhost).** Leave `LIVE__PUBLIC_URL=http://127.0.0.1:8000`,
   register `http://127.0.0.1:8000/kite/callback` as the redirect URL of your Kite app, keep the
   API running, and open `http://127.0.0.1:8000/kite/login` in the Mac's browser (or click
   "Log in to Kite" on the Watch alerts page, or run `backtestlab kite login`). The Telegram
   message tells you when to; the link in it only opens on the Mac. Nothing is exposed to a
   network, which is also the most secure setup.

   **If your browser answers `127.0.0.1` with "HTTP ERROR 403"** (a Screen Time web filter or a
   browser extension can do this) but opens `http://localhost:8000/health`, use `localhost`
   everywhere instead: redirect URL `http://localhost:8000/kite/callback` in the Kite developer
   console, `LIVE__PUBLIC_URL=http://localhost:8000`, and open
   `http://localhost:8000/kite/login`. Restart the scheduler after changing `LIVE__PUBLIC_URL`.

   **To tap the link from your phone instead**, it must open there and Kite must redirect back to
   the Mac Mini.
   `127.0.0.1` will not work. The simplest private way is Tailscale on the Mac Mini and the phone:
   `tailscale serve --bg 8000` gives an `https://<mac-mini>.<tailnet>.ts.net` address that only
   your devices reach; use it as `LIVE__PUBLIC_URL`, and register
   `<that URL>/kite/callback` as the redirect URL of your Kite app. Set `API_TOKEN` too: the login
   and callback routes stay open, everything else needs the token. Never expose the API to the
   open internet.
4. Keep it running (Mac Mini): from the project folder run

   ```bash
   deploy/macos/install.sh
   ```

   It installs two launchd agents (the API and `schedule serve`) that start at login and restart
   if they stop; logs go to `data_store/logs/`. Turn on automatic login and stop the Mac from
   sleeping (System Settings -> Energy: prevent automatic sleeping when the display is off), since
   launch agents run only inside a logged-in session. Restart them after changing `.env`:
   `launchctl kickstart -k gui/$(id -u)/com.backtestlab.scheduler` (and `.api`).

Check the whole setup any time with one read-only command (sends nothing, asks Kite nothing;
`install.sh` runs it at the end):

```bash
uv run backtestlab alerts doctor
```

It lists OK / WARN / FAIL for the alert switch, Telegram, login link, API, API token, launchd
agents, Kite login, holiday list and daily data, each with what to do. After setup, the daily
routine is: sign in when the nudge arrives.

Other knobs: `SCHEDULE__TREND_SCAN_FROM / _UNTIL / _MINUTES`, `SCHEDULE__TREND_FINAL_TIME`,
`SCHEDULE__TREND_RSI_MIN`, `SCHEDULE__TREND_NIFTY_SMA`, `LIVE__LOGIN_REMINDER_TIMES`. If
`LIVE__ENABLED=true`, live trading's own login reminders are used instead of a second set.

## Limits

* Daily history must be current to the previous session. The 16:05 candle update keeps it so,
  but it needs that day's login: skip a day's login and the next morning's ETFs are listed as
  skipped (stale), never guessed.
* Intraday triggers can vanish by the close. Trust the 15:40 message.
* The alert says which ETFs fired. It does not apply the simulation's slot and cash rules, so it
  does not say which the fund would have bought.
* Never exercised against real Kite or Telegram: tests use fakes. Whether Kite accepts a
  Tailscale address as a redirect URL is unverified; if it refuses, use a public HTTPS address in
  front of the Mac Mini that forwards only `/kite/login` and `/kite/callback`.

`backtestlab alerts select|show|scan` do the same from the terminal (`scan` needs today's login).
