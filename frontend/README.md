# Backtest Lab web (React)

React + Vite + TypeScript UI for the Backtest Lab API. It is a thin shell: every number comes
from FastAPI (`backtestlab/api`), which calls `services/`.

```bash
make web-install                         # once: npm ci in frontend/
uv run backtestlab api serve --port 8000 # terminal 1
make web-dev                             # terminal 2 → http://localhost:5173
```

- `/api/*` is proxied to `http://localhost:8000` (override with `BACKTESTLAB_API_URL`). If the
  API runs with `API_TOKEN`, export the same variable before `make web-dev`; the proxy adds the
  header so the token never reaches the browser bundle.
- Typed client: `openapi.json` (exported from FastAPI) → `src/api/schema.d.ts`
  (`openapi-typescript`) → `src/api/client.ts` (`openapi-fetch`). Regenerate with
  `make api-types` after any route change; `tests/api/test_openapi_snapshot.py` fails until you do.
- Data fetching: TanStack Query hooks in `src/api/hooks.ts`. Charts: Recharts.
- Design: shared with fii-tracker. Tailwind v4 with semantic theme tokens in `src/index.css`
  (light and dark), indigo sidebar with page groups (`src/shell/routes.ts`), ⌘B folds it to a rail.
- All times are shown in Asia/Kolkata via `src/lib/format.ts`.
- Checks: `make web-check` (tsc, oxlint, prettier, vitest).

| Route | Page |
|---|---|
| `/` | Overview: API health, latest runs |
| `/runs` | All stored runs, filter by strategy |
| `/runs/:runId` | Metrics, equity + drawdown, trades |
| `/plugins` | Strategies / indicators / patterns with parameter schemas |

Rules for working here: `.claude/rules/frontend.md`.
