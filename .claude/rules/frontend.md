---
paths:
  - "frontend/**"
---
# frontend/ (React + Vite + TypeScript + Tailwind)

The design and page rules come from fii-tracker's `web/`; two of its rules are replaced here
(marked **backtest-lab**) because this repo has a real engine with costs and sizers.

## Data and the API
- A thin shell like `dashboard/`: no trading logic, no simulation in the browser. Signals,
  fills, sizing, charges and metrics come from the API (services/ → engine/). If a page needs a
  new number, add it to a service and expose it.
- Talk to the API only through `src/api/client.ts` (`api` + `unwrap`) and the hooks in
  `src/api/hooks.ts` (TanStack Query). Never a bare `fetch`, never a hard-coded `:8000` URL.
- `src/api/schema.d.ts` and `openapi.json` are generated: never edit them. After changing any
  FastAPI route run `make api-types` (the pytest snapshot test fails until you do). Routes that
  return plain dicts are typed by hand in `src/api/types.ts`; prefer a pydantic `response_model`.
- Long work (backtests, experiments, BTST) is a job: POST returns `{id}`, poll `/jobs/{id}` with
  `refetchInterval` until done/failed.
- Never wire a button to `/live/arm`, `/live/kill` or `/live/run` without dry-run semantics and a
  typed confirmation; get `live-safety-reviewer` to review it.

## Never type a result into the code
Every figure from the data (signal counts, hit rates, CAGR, drawdowns, "N of M", how many
symbols or years) is read from the API response when the page runs. Only inputs are constants
(thresholds, targets, hand-picked lists), and labels describing them read their size from the
constant (`TARGETS.length`). Sentences built from figures stay neutral ("X against Y"), never
"safer" / "better": the comparison can flip with new data.

## Design
- Colours: only the semantic Tailwind tokens from `src/index.css` (`bg-bg`, `bg-surface`,
  `bg-surface-2`, `border-line`, `text-ink`…`text-ink-4`, `text-accent`, `text-gain`,
  `text-loss`, `text-warn`, `*-soft` washes, `nav-*`, `marigold`). No raw hex or Tailwind palette
  colours (`slate-*`, `emerald-*`) in components: both light and dark themes must stay right.
- Fonts: `font-display` (Bricolage Grotesque) for headings and stat values, IBM Plex Sans body,
  `num` / tabular figures for every number column.
- Reuse `src/components/styles.ts` (`TABLE_WRAP`, `TH`, `TD_NUM`, `INPUT`, `PILL_GROUP` + `pill()`,
  `badge()`, `CHART`) and `ui.tsx` (`Card`, `Stat`, `StatGrid`, `Loading`, `Empty`, `ErrorBox`)
  instead of new one-off styles. Profit/loss colour via `tone()` from `lib/format.ts`.
- Times through `istDate` / `istDateTime` (forced Asia/Kolkata), money through `inr()`; a missing
  value renders `–`. If a page can't fill a column, show `–`; don't drop the column.

## Navigation
Every page is a route in `src/shell/routes.ts` under a sidebar group, with `name`, a `scope` line
(what it runs on), `title` and `blurb`, plus its element in `PAGES` in `Shell.tsx`. Detail pages
use `nav: false`. Pages never draw their own page title or links to other pages: the shell does.
Add a new group (and its `GroupIcon`) only when it has a page.

## Strategy pages (BTST, ETF Top-N and every future group strategy)
- One layout for every strategy that runs on a group of instruments, so they read the same. The
  first one built becomes the reference; later ones copy its structure, column names and order,
  section order and wording, changing only the signal, instruments and data source.
- Header card `<Group> · <Strategy>` with one sentence giving the exact entry rule, the fill
  (next bar's open unless the strategy says otherwise) and the targets measured.
- Two tabs, `Signals` | `Results`, as a pill toggle (`role="group"`), opening on Signals. Results
  mounts when first opened, and both stay mounted so switching keeps loaded data and selections.
- Targets are always listed **highest first** (+5%, +4%, … +1%) in cards, column groups, pickers,
  chips and sentences. Store `TARGETS` in that order and map over it; never re-sort ascending.
- Pool / equity value over time is always a **line** chart (never bars): a year-end line and a
  month-end line, with a dashed line at the starting capital.
- Trade ledgers: Exit condition is the last column. No Outcome column; colour each row by outcome
  (`bg-gain-soft` target hit / success, `bg-warn-soft` skipped / breakeven, `bg-loss-soft` not
  reached / failure) with the colour key above the table, outside it.
- **backtest-lab: costs.** Results always include Zerodha charges and slippage from the engine
  (`engine/costs/zerodha.py`); never show a "no brokerage, tax or slippage" result.
- **backtest-lab: sizing.** Position size comes from the engine's sizers or the service's own
  rules (e.g. BTST pool replay), chosen in the request; the page never sizes trades itself. A
  slot picker is fine when the service exposes slots.

- **Strategy and period are always user choices** (strategy picker + its params + From / To
  year): see `.claude/rules/strategy-pages.md`. Every new strategy page includes them.

## Checks
Tests: vitest + Testing Library next to the file (`x.test.ts`), no network (mock `api`).
Gate: `npm --prefix frontend run check` (tsc, oxlint, prettier, vitest).
