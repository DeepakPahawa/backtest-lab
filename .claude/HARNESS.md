# Claude Code harness for backtest-lab

Goal: correct results (no lookahead, no silent golden drift, no real orders) for the fewest
tokens. Cheap, deterministic work goes to hooks; noisy work goes to subagents with short
reports; knowledge loads only when the files it's about are touched.

| Piece | File(s) | Role | Loaded / runs when | Token effect |
|---|---|---|---|---|
| Project memory | `CLAUDE.md` | Commands, layers, 6 invariants | Every session (~700 tokens) | Replaces re-exploring the repo |
| Rule: simulation | `rules/simulation-correctness.md` | Lookahead, fills, costs, goldens | Touching engine/strategies/indicators/patterns/sdk/experiments, btst/etf_topn/pool_sim | Only paid when relevant |
| Rule: live | `rules/live-trading.md` | Real-money safety | Touching live/, Kite, scheduler | " |
| Rule: core | `rules/core-domain.md` | No infra imports, mypy strict | Touching core/ | " |
| Rule: shells | `rules/app-shells.md` | Service-first, router/page wiring | Touching api/cli/dashboard/services | " |
| Rule: data | `rules/data-layer.md` | IST, bar labels, SQLite/Postgres | Touching data/, results/ | " |
| Rule: data history | `rules/data-history.md` | 1D from 2001 (floor 2017), 1H from 2017; Kite → Yahoo → NSE bhavcopy; adjustment per source; cross-source validation rules | Touching data/, data CLI, vendor/fetch scripts | " |
| Rule: frontend | `rules/frontend.md` | API client only, generated types, IST, jobs; fii-tracker design + page rules (tokens, routes, strategy page layout, targets highest first, line charts, no typed-in results) | Touching frontend/ | " |
| Rule: strategy catalogue | `rules/strategy-catalog.md` | One strategy per idea: check before adding, merge copies into params, `aliases` for retired names, `<market>_<style>` names, title/family metadata, stock strategies need stop + liquidity floor | Touching strategies/, services/plugins.py, sdk/rules.py, Plugins page | " |
| Rule: strategy in UI | `rules/strategy-in-ui.md` | "Create a strategy" = backend + React UI + server-side run, verified in the running app | Any request to create/add a strategy (no path scope) | " |
| Rule: tests | `rules/tests.md` | Synthetic-only, truncation tests | Touching tests/ | " |
| Agent `test-runner` | `agents/test-runner.md` (Haiku) | Staged lint→mypy→tests→goldens | `/verify`, or main agent after edits | Test output stays out of main context; ≤20-line report |
| Agent `lookahead-auditor` | `agents/lookahead-auditor.md` (Sonnet, read-only) | Bias review | After strategy/engine/simulator changes | Reads code in its own context |
| Agent `live-safety-reviewer` | `agents/live-safety-reviewer.md` (Sonnet, read-only) | Risk gate / idempotency review | After any live/ change | " |
| Agent `backtest-analyst` | `agents/backtest-analyst.md` (Sonnet) | Runs CLI backtests, summarises | `/backtest`, or "how did X perform" | CLI tables stay out of main context |
| Agent `market-data-fetcher` | `agents/market-data-fetcher.md` (Sonnet) | Fetch/backfill/check candles: Kite first, else Yahoo/NSE via `scripts/vendor_history.py`; validates each series | "get X since 2001", "is X's data right?" | Fetch logs stay out of main context |
| Agent `strategy-builder` | `agents/strategy-builder.md` (Sonnet) | Idea → catalogue check → YAML/Python strategy with metadata, tests, no-lookahead test, report | `/new-strategy`, or "build me a strategy" | Strategy drafting stays out of main context |
| Skill `/new-strategy` | `skills/new-strategy` | Forks into `strategy-builder` | User asks for a new/merged strategy (auto) | Forked context |
| Skill `/add-plugin` | `skills/add-plugin` | Strategy/YAML/indicator/pattern/data source recipe | User asks to add one (auto) | Scaffolder instead of hand-writing |
| Skill `/feature-slice` | `skills/feature-slice` | Service → API → dashboard → tests (BTST/ETF Top-N pattern) | New page/simulator (auto) | Points at the 4 reference files only |
| Skill `/verify` | `skills/verify` | Forks into `test-runner` | "verify", before "done" (auto) | Forked context |
| Skill `/backtest` | `skills/backtest` | Forks into `backtest-analyst` | Performance questions (auto) | Forked context |
| Skill `/golden-update` | `skills/golden-update` | Regenerate + explain goldens | **Only when you type it** | Description not even loaded |
| Hook `guard_bash.sh` | PreToolUse Bash | Deny live orders/arm/kill/Kite login, `.env`, data wipes; ask for force-push, golden regen | Before every Bash call | 0 tokens unless it fires |
| Hook `post_edit.sh` | PostToolUse Edit/Write | ruff fix+format `.py`; prettier+oxlint `.ts/.tsx/.css`; report leftovers; 1× golden and 1× api-types nudge | After every edit | Kills lint round-trips |
| Hook `validate_fetch.sh` | PostToolUse Bash | After a daily `data fetch`/`data import` that wrote bars: `vendor_history.py validate` against a second source (universes: 10 sampled); MISMATCH → exit 2 | After those commands only | Silent otherwise; summary ≤40 lines |
| Hook `check_strategy.sh` | PostToolUse Edit/Write on `strategies/*` | Strategy still loads; `test_strategy_catalog.py` (title+family, no duplicate rules, stock stop) → exit 2 with failures | After strategy edits only | Silent otherwise (~3 s) |
| Hook `stop_typecheck.sh` | Stop | mypy on edited `.py`; `tsc -b` if frontend edited | When Claude tries to finish | Catches type errors without a full run |
| Contract test | `tests/api/test_openapi_snapshot.py`, `make api-types` | OpenAPI snapshot ↔ routes; TS types from it | pytest / after route edits | Backend and React can't drift silently |
| Permissions | `settings.json` | Allow read-only/test cmds; ask for push/commit/data fetch; deny `.env`, Kite session, golden JSON, uv.lock reads | Always | Fewer prompts; blocks huge-file reads |

Typical flows
- New strategy: `/new-strategy <idea>` (forks `strategy-builder`: catalogue check → rules → tests →
  `lookahead-auditor`). Manual route: `/add-plugin strategy gap_fade ...` → edits (post_edit hook formats) →
  `test-runner` + `lookahead-auditor` → Stop hook mypy → you run `/golden-update` if pinned.
- New simulator page: `/feature-slice ...` → `make api-types` → React page → same checks →
  preview `api` + `web`.
- Live change: rule auto-loads → `live-safety-reviewer` must say SAFE.
- Data: `market-data-fetcher` → `data fetch --from 2001-01-01` (or Yahoo/NSE + `data import`) →
  `validate_fetch.sh` cross-checks → agent explains any MISMATCH.
- Question about results: `/backtest etf_trend --universe NIFTYETF --from 2022-01-01`.
