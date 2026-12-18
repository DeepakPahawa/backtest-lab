# "Create a strategy" means working in the UI, end to end

Applies whenever the user asks to create, add or build a strategy (no path scope: it must load
before any file is touched). A strategy is **not done** when the YAML/plugin exists. It is done
when the user can open the React app, pick it, and see it run on server data.

Deliver all of these in one change:

1. **Backend**: the strategy (see `strategy-catalog.md`; check for a duplicate first), plus a
   service function and pydantic request/response if it needs more than the generic run
   (`feature-slice` skill). Routes are thin and call the service. Run `make api-types` after any
   route change.
2. **React UI** (`frontend/`): the strategy must be reachable from the app, not just the CLI.
   - It shows on the Plugins page with its parameters (automatic via `params_model` / YAML params).
   - It can be chosen and run on the existing strategy pages (`TrendOptions`, see
     `strategy-pages.md`) or, if it needs its own view, gets a page + route + nav entry.
   - Params are editable in the UI; period (From/To year) and instruments are pickable.
3. **Data comes from the server.** The UI sends only the request (strategy, params, period,
   instruments); the backend loads stored data, runs the simulation and returns results. No
   numbers, signals or trades computed or hard-coded in the browser, no sample data baked into
   the frontend. Long runs use the job pattern in `frontend.md`.
4. **Verify in the running app**, not just tests: start `api` + `web` via `.claude/launch.json`,
   open the page, run the strategy, confirm results render with no console or network errors.
   Use synthetic data (`backtestlab sample load`) if real data is absent, and say so.
5. **Gates**: `make check-all` (backend + `make web-check`), and `/golden-update` only if existing
   numbers moved on purpose.

If part of this can't be done (no data, API change blocked), say which part is missing in the
final message; never report a backend-only strategy as finished.
