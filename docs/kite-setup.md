# Kite Connect setup

BacktestLab reads history from Zerodha's Kite Connect API. You need a Kite Connect developer
app, and a **paid Kite Connect subscription that includes historical data** (the free tier does
not serve candles; check Zerodha's current plans). Without Kite you can still explore the
platform on [sample data](operations.md#sample-data).

## 1. Create the app (once)

1. Sign in at <https://developers.kite.trade> and create an app.
2. Set its **redirect URL**:
   - Docker / API / dashboard login: `http://127.0.0.1:8000/kite/callback`
   - CLI login (`backtestlab kite login`): `http://127.0.0.1:5000/kite/callback`
     (`KITE_CALLBACK_PORT`). The app has a single redirect URL: use the one for how you log
     in, or create two apps.
3. Copy the API key and secret into `.env` (never commit it; `.env` is git-ignored):

```bash
cp .env.example .env
# KITE_API_KEY=...
# KITE_API_SECRET=...
# leave KITE_ACCESS_TOKEN empty: the login caches it
```

## 2. Log in (every trading day)

Kite access tokens expire at about **06:00 IST** every day. There is no way around this: Zerodha
requires an interactive login (with 2FA), and BacktestLab does not store your password or TOTP
secret and does not automate the login page.

| How | Steps |
|---|---|
| Dashboard (Docker or local) | Data page -> *Log in to Kite* -> sign in on Zerodha -> you land on `/kite/callback`, which stores the session |
| CLI | `backtestlab kite login` (opens a browser, receives the callback) or `--no-callback` to paste the `request_token` / redirect URL |
| API | `GET /kite/login-url`, open the URL, Kite redirects to `/kite/callback` |

`backtestlab kite status` (or the Data page) shows whether the session is valid. The token is
cached in `DATA_DIR/.kite_session.json` (mode 0600), shared by the API and the scheduler through
the data volume; it never appears in logs or error messages.

## 3. Get data

```bash
backtestlab data instruments sync                     # NSE, BSE, NFO, BFO master
backtestlab data fetch --universe NIFTY50 --interval day --from 2015-01-01
backtestlab data fetch --universe NIFTY50 --interval 60minute --from 2023-01-01
backtestlab data check                                # quality report
```

A real fetch of a symbol **replaces** its sample series, never merges with it.

The scheduler then keeps it current: [operations.md](operations.md#daily-jobs). Log in before
16:00 IST; if you forget, jobs retry every 15 minutes (up to 4 times) and succeed as soon as you
log in.

## Limits to know

- **Rate**: Kite allows about 3 historical requests per second (`KITE_HIST_RATE`); the client
  throttles itself and backs off on HTTP 429.
- **Window per request** (days): minute 60, 3/5/10-minute 100, 15/30-minute 200, 60-minute 400,
  day 2000. The fetcher chunks requests accordingly; if Zerodha changes them:
  `backtestlab data limits --set minute=60`.
- **Depth**: what Kite returns depends on the interval and your plan; check
  `backtestlab data ls` after the first fetch rather than assuming.
- **Expired contracts**: Kite serves no candles for expired options (see
  [limitations.md](limitations.md)).
- **Token expiry mid-job**: a fetch stops with exit code 2; log in and resume with
  `backtestlab data fetch --resume JOB_ID`.
