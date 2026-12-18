# Live trading (ETF EMA/RSI → Kite)

Backtest Lab can trade the ETF strategy for real through Zerodha Kite, or simulate it on paper
first. You log in to Kite once a day with one tap. The scheduler does the rest.

> **Real money.** This places real CNC (delivery) orders on your account with **no stop-loss**.
> Run it in paper mode first, keep the rupee caps small, and read the whole page before arming it.

## What it does

| When (IST, trading days) | What |
|---|---|
| 08:45 and 14:30 | If no Kite session is cached, send a login link (`{LIVE__PUBLIC_URL}/kite/login`). |
| 15:00 (`LIVE__EVAL_TIME`) | Check `etf_ema_rsi_5pct` on today's daily candle as it stands (stored history plus a bar built from the live quote) for every watched ETF. |
| On a signal | Buy CNC with at most **50%** (`LIVE__MAX_ALLOC_PCT`) of the cash still free in this run. A marketable LIMIT is priced at LTP + 10 bps. |
| When the buy fills | Place a **GTT sell at average price × 1.05** (`LIVE__TARGET_PCT`). It sits at Zerodha, so it works even while Backtest Lab is down. |
| Every 2 min, 09:15–15:35 | Reconcile: sync fills, retry a failed GTT, close positions whose GTT triggered, warn if a GTT disappeared. |

The signal is the same rule as the backtests: EMA 9 crosses above EMA 26 on a daily bar while
RSI(14) > 50 (`backtestlab/strategies/etf_income.yaml` (old name `etf_ema_rsi_5pct` is an alias)). Backtest it with:

```bash
backtestlab strategy run etf_income NIFTYBEES BANKBEES GOLDBEES --tf D1
```

Checking at 15:00 uses a candle that is not finished yet. The last 30 minutes can undo a
crossover, which a backtest on closed bars never sees. Move `LIVE__EVAL_TIME` closer to 15:30
to narrow the gap.

### Sizing when several ETFs signal on the same day

Cash is read once per run. Each buy takes up to 50% of what is **left**, so two signals on ₹1,00,000
of cash use ₹50,000 and then ₹25,000. Each buy is also capped by `LIVE__MAX_ORDER_VALUE`, and
the day's total by `LIVE__MAX_DAILY_VALUE`. The bot holds one position per ETF: a symbol that is
held, or has a buy still working, is skipped.

## Safety controls

The risk gate (`backtestlab/live/risk.py`) runs these checks before every order, in this order:

1. The kill switch is off.
2. `LIVE__ENABLED=true`, and in live mode the account is **armed**.
3. It is a trading day and the market is open.
4. The ETF is not already held or being bought, and was not already ordered today.
5. Fewer than `LIVE__MAX_ORDERS_PER_DAY` orders today.
6. At least one unit fits within the limits.
7. The per-order and per-day rupee caps are not exceeded.

On top of the gate:

- **Idempotency.** There is one order per (day, strategy, symbol), enforced by a database unique
  constraint, so a rerun or restart cannot buy twice.
- **Unknown outcomes.** Order placement is never retried blindly. After a timeout or a dropped
  connection, the order is looked up by its tag (`bl<yymmdd><symbol><hash>`). If the broker has
  no such order after 10 minutes, it is marked FAILED.
- **Kill switch.** It stops new buys only. Targets for buys that already filled are still placed,
  because they only ever sell.
- **Audit trail.** Every signal, decision, broker call and GTT is recorded in `live_audit`.

## Security

| Concern | How it's handled |
|---|---|
| Kite password / TOTP | Never stored. Zerodha's own page handles the daily login; the bot only gets the daily access token. |
| Access token at rest | `DATA_DIR/.kite_session.json`, mode 0600. Set `SESSION_ENCRYPTION_KEY` to encrypt it (Fernet). |
| API access | Set `API_TOKEN`: every call then needs `Authorization: Bearer …`, except `/health`, `/kite/login` and `/kite/callback`. The API **refuses to start** in live mode without it. The dashboard sends it from `API_TOKEN` / `BACKTESTLAB_API_TOKEN`. |
| Login CSRF | The browser callback must carry the `state` of the login link that was handed out. |
| Logs | Tokens, the Telegram bot token and `Authorization` values are redacted. kiteconnect's debug logging is capped. |
| Exposure | Ports are bound to 127.0.0.1 in docker-compose. To log in from a phone, put the API behind HTTPS (a reverse proxy or a tunnel) and set `LIVE__PUBLIC_URL` to that address. |

Generate the keys:

```bash
backtestlab live gen-key
```

### Static IP (SEBI retail-algo rules)

Under SEBI's framework for retail algorithmic trading, brokers require order-placement API calls
to come from a **static IP registered with them**. Run the scheduler on a machine or server with
a static IP and register it in the Kite developer console. Check Zerodha's current requirements
before going live. Reading quotes and history is not affected.

## Setup

1. Configure Kite: see [kite-setup.md](kite-setup.md). For logging in from a phone, the app's
   redirect URL must be `{LIVE__PUBLIC_URL}/kite/callback`.
2. Optional: Telegram notifications. Create a bot with @BotFather and set
   `LIVE__TELEGRAM_BOT_TOKEN` and `LIVE__TELEGRAM_CHAT_ID`.
3. Make sure the watchlist has stored daily history:
   `backtestlab data fetch --symbols NIFTYBEES,BANKBEES,GOLDBEES --interval 1D`. Each run also
   tops it up, and refuses to trade on history that is not complete up to the previous session.
4. Paper mode: in `.env` set `LIVE__ENABLED=true` (`LIVE__MODE=paper` is the default), then run:

   ```bash
   backtestlab kite login
   backtestlab live run            # dry run: shows signals and sizes, places nothing
   backtestlab schedule serve      # or: docker compose up
   ```

   Paper orders fill against live Kite quotes, from `LIVE__PAPER_CASH`.
5. Live mode: set `API_TOKEN`, register the static IP, set small caps, set `LIVE__MODE=live`, and
   restart. Then run:

   ```bash
   backtestlab live arm            # asks you to type LIVE
   ```

## Daily operation

- Tap the login link when it arrives (or use the dashboard's Data page, or `backtestlab kite login`).
  Without a session the 15:00 check is skipped, retried every 15 minutes, and you are notified.
- Monitor and control from the dashboard's **Live trading** page or the CLI:

  ```bash
  backtestlab live status
  backtestlab live kill --reason "news day"     # stop new buys
  backtestlab live kill --off
  backtestlab live watchlist NIFTYBEES GOLDBEES JUNIORBEES
  backtestlab live orders
  backtestlab live positions
  backtestlab live arm --disarm
  ```

- API: `GET /live/status`, `POST /live/kill`, `POST /live/arm`, `PUT /live/watchlist`,
  `POST /live/run` (dry run by default; a real run in live mode needs `confirm: "LIVE"`),
  `POST /live/reconcile`, and `GET /live/signals|orders|positions|audit`.

## Limitations

- Daily (1D) rule strategies only, long only. Only the strategy's `entry_long` rule is used; the
  exit is always the GTT target.
- A triggered GTT is recorded as closed at the target price. If the triggered sell order is not
  filled (for example, the price touches the target and falls back), check Kite.
- Kite GTTs expire after one year. An expired or deleted GTT marks the position `GTT_GONE` and
  sends a warning; it is not re-placed automatically.
- With no stop-loss, a position can stay open, and losing, indefinitely.
- One strategy and watchlist per deployment. The engine is per-config, so running another
  strategy means another config, broker or notifier, not new engine code.
