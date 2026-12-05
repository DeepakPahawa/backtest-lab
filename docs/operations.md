# Operations

## Docker: fresh clone to working platform

```bash
git clone <repo> && cd backtest-lab
cp .env.example .env            # set KITE_API_KEY and KITE_API_SECRET (optional for a first look)
docker compose up --build
```

| Service | URL / role |
|---|---|
| `dashboard` | <http://localhost:8501>: Data, Backtest, Results, Leaderboard, Patterns |
| `api` | <http://localhost:8000/docs>: FastAPI; also Kite's login redirect target |
| `scheduler` | runs the [daily jobs](#daily-jobs); no port |
| `db` | Postgres 16: the results database (not published to the host) |

On first start the `api` container loads [sample data](#sample-data) (disable with
`SEED_SAMPLE_DATA=false`), so the dashboard has candles, three sample strategy runs and a
leaderboard immediately. **Then log in to Kite** (Data page -> *Log in*; set the app's redirect URL to
`http://127.0.0.1:8000/kite/callback`, see [kite-setup.md](kite-setup.md)) and fetch real data:

```bash
docker compose exec api backtestlab data instruments sync
docker compose exec api backtestlab data fetch --universe NIFTY50 --interval day --from 2015-01-01
```

State lives in two named volumes: `data` (candles, SQLite metadata, Kite session, job state) and
`pgdata` (results). `docker compose down` keeps both; `down -v` deletes them. Ports are bound to
`127.0.0.1` only; put an authenticated reverse proxy in front before exposing them: **the API and
dashboard have no login of their own**, and anyone who can reach them can use your Kite session.

Back up with `docker compose exec db pg_dump -U backtestlab backtestlab > results.sql` and a copy of the `data` volume
(`docker run --rm -v backtest-lab_data:/data -v $PWD:/out alpine tar czf /out/data.tgz /data`).

> The `docker` job in CI (`.github/workflows/ci.yml`) builds this stack, waits for it to be
> healthy, and checks `/health`, the dashboard's health endpoint and a leaderboard query served from
> Postgres. The `postgres-results` job runs the sample load and a leaderboard against a live
> Postgres service container.

## Without Docker

```bash
make install                    # uv sync --extra dashboard
cp .env.example .env
uv run backtestlab sample load  # demo data (optional)
uv run backtestlab api serve    # terminal 1
uv run backtestlab dashboard serve   # terminal 2
uv run backtestlab schedule serve    # terminal 3 (daily jobs)
```

To use Postgres for results without Docker: `uv sync --extra postgres` and
`RESULTS_DATABASE_URL=postgresql+psycopg://user:pw@host/db` (the schema is created on first use).

## Daily jobs

`backtestlab schedule serve` (the `scheduler` container) runs on **NSE trading days**, in IST:

| Job | Default | What |
|---|---|---|
| `instruments_sync` | 16:00 | Sync the NSE / BSE / NFO / BFO instrument master (lot sizes, new contracts; expired contracts are kept) |
| `candle_update` | 16:05 | Incremental update of every stored Kite series, every timeframe, up to now |
| `options_capture` | 16:20 | Store today's candles for the live option chain of each tracked underlying: the only way to build expired-options history ([limitations.md](limitations.md)) |

Configure with environment variables: `SCHEDULE__INSTRUMENTS_TIME`, `SCHEDULE__UPDATE_TIME`,
`SCHEDULE__OPTIONS_TIME` (`HH:MM`), `SCHEDULE__OPTIONS_UNDERLYINGS` (`NIFTY,BANKNIFTY`; empty
disables the job), `SCHEDULE__OPTIONS_EXPIRIES` (nearest expiries, default 2),
`SCHEDULE__OPTIONS_INTERVAL` (default `minute`), `SCHEDULE__RETRIES` (default 4),
`SCHEDULE__RETRY_MINUTES` (default 15).

Behaviour worth knowing:

- Each job runs **once per trading day**, at or after its time. A scheduler that starts at 19:00
  catches up what is due that day; weekends and NSE holidays (`nse_holidays.yaml`) are skipped.
- **No Kite session -> `SKIPPED`**, retried every `RETRY_MINUTES` until it works or the retries
  run out (a failure retries the same way). Log in before 16:00 and nothing is lost; a missed
  `candle_update` is made up by the next one, but a missed `options_capture` is gone.
- Every attempt is appended to `DATA_DIR/schedule/runs.jsonl`.

```bash
backtestlab schedule list                    # jobs, next due, last result
backtestlab schedule history --limit 20
backtestlab schedule run candle_update       # run one now
backtestlab schedule serve --once            # run what is due, exit (for cron / a CronJob)
```

## Sample data

`backtestlab sample load` writes synthetic 1H + 1D bars (2022-2024, NIFTY 50 symbols, real NSE
sessions) marked `source=sample`, then runs `sma_crossover`, `rsi_mean_reversion` and
`buy_and_hold` once so Results and Leaderboard are populated. `--no-demo` skips the runs;
`--if-empty` is what the container uses (it never touches a store that has candles).
`backtestlab sample clear` removes it. A real fetch of a symbol replaces its sample series.
**It is not market data**: use it to learn the tool, not to judge a strategy.

## Tests, CI and golden files

```bash
make ci              # ruff, mypy, pytest with coverage, coverage floors: exactly what CI runs
make test            # just pytest (about 40 s)
make golden          # only the golden-file regression tests
```

CI (`.github/workflows/ci.yml`) runs lint (`ruff check`, `ruff format --check`), `mypy`, the
tests with coverage, and fails if **core, engine, indicators or patterns drop below 85%**
(`scripts/check_coverage.py`; they are at 93-99%; the whole package is at 87%). Separate jobs
run the results database against a live Postgres and smoke-test the Docker stack.

### Golden files

`backtestlab/tests/golden/data/*.json` hold, for fixed synthetic data: every trade, summary
metric and equity tail of each sample strategy (`strategy_*.json`), indicator values
(`indicators.json`) and detections of all pattern detectors (`patterns.json`). The tests compare
to 1e-9 relative, so **a change to an engine rule, a cost, an indicator or a detector that moves
a number fails the build and names the first differences**. If the change is intended:

```bash
make golden-update          # UPDATE_GOLDEN=1 pytest backtestlab/tests/golden
git diff backtestlab/tests/golden/data    # review every moved number, then commit with the change
```

A golden must hold trades (`test_goldens_are_not_empty`): an empty one would pin nothing. The
numbers were also verified identical before and after the performance work in
[performance.md](performance.md).
