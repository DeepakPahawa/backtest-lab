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
| Rule: tests | `rules/tests.md` | Synthetic-only, truncation tests | Touching tests/ | " |
| Agent `test-runner` | `agents/test-runner.md` (Haiku) | Staged lint→mypy→tests→goldens | `/verify`, or main agent after edits | Test output stays out of main context; ≤20-line report |
| Agent `lookahead-auditor` | `agents/lookahead-auditor.md` (Sonnet, read-only) | Bias review | After strategy/engine/simulator changes | Reads code in its own context |
| Agent `live-safety-reviewer` | `agents/live-safety-reviewer.md` (Sonnet, read-only) | Risk gate / idempotency review | After any live/ change | " |
| Agent `backtest-analyst` | `agents/backtest-analyst.md` (Sonnet) | Runs CLI backtests, summarises | `/backtest`, or "how did X perform" | CLI tables stay out of main context |
| Skill `/add-plugin` | `skills/add-plugin` | Strategy/YAML/indicator/pattern/data source recipe | User asks to add one (auto) | Scaffolder instead of hand-writing |
| Skill `/feature-slice` | `skills/feature-slice` | Service → API → dashboard → tests (BTST/ETF Top-N pattern) | New page/simulator (auto) | Points at the 4 reference files only |
| Skill `/verify` | `skills/verify` | Forks into `test-runner` | "verify", before "done" (auto) | Forked context |
| Skill `/backtest` | `skills/backtest` | Forks into `backtest-analyst` | Performance questions (auto) | Forked context |
| Skill `/golden-update` | `skills/golden-update` | Regenerate + explain goldens | **Only when you type it** | Description not even loaded |
| Hook `guard_bash.sh` | PreToolUse Bash | Deny live orders/arm/kill/Kite login, `.env`, data wipes; ask for force-push, golden regen | Before every Bash call | 0 tokens unless it fires |
| Hook `post_edit.sh` | PostToolUse Edit/Write | ruff fix+format the file; report leftovers; 1× golden nudge | After every edit of a `.py` | Kills lint round-trips |
| Hook `stop_typecheck.sh` | Stop | mypy on files edited this session | When Claude tries to finish | Catches type errors without a full run |
| Permissions | `settings.json` | Allow read-only/test cmds; ask for push/commit/data fetch; deny `.env`, Kite session, golden JSON, uv.lock reads | Always | Fewer prompts; blocks huge-file reads |

Typical flows
- New strategy: `/add-plugin strategy gap_fade ...` → edits (post_edit hook formats) →
  `test-runner` + `lookahead-auditor` → Stop hook mypy → you run `/golden-update` if pinned.
- New simulator page: `/feature-slice ...` → same checks → preview `api` + `dashboard`.
- Live change: rule auto-loads → `live-safety-reviewer` must say SAFE.
- Question about results: `/backtest etf_ema_rsi_trend --universe NIFTYETF --from 2022-01-01`.
