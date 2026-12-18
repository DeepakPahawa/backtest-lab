---
name: feature-slice
description: Build a new analysis or simulator end to end in backtest-lab — service + pydantic request, FastAPI route, React page (and/or Streamlit page), optional CLI/script, tests — following the BTST and ETF Top-N pattern. Use when the user wants a new page, simulation, scanner or report exposed in the app.
argument-hint: "<feature name> <what it computes>"
---
Build feature slice: $ARGUMENTS

Reference implementation (read the smallest pieces you need, not whole files):
`services/etf_topn.py` (docstring = rules), `api/routes/etf_topn.py` (8 lines),
`dashboard/views/etf_topn.py` (`render()` + `_show()`), `tests/test_etf_topn.py`.

1. **Rules first.** Write the service module docstring: inputs, signal timing, fills, sizing,
   charges, exit, win/loss definition. Confirm anything ambiguous with the user before coding.
2. **Service** `backtestlab/services/<name>.py`: `<Name>Request(BaseModel)` with validators and a
   single `run_<name>(req) -> dict[str, Any]`. Load candles via the existing data helpers
   (grep how `etf_topn` loads bars); costs from the dated Zerodha rates helper, not literals.
3. **Tests** `backtestlab/tests/test_<name>.py` on synthetic bars: one hand-computed small case,
   one no-lookahead truncation case, validation errors.
4. **API** `backtestlab/api/routes/<name>.py` with `router = APIRouter(prefix="/<name>")`, then add
   the module to the import and the router tuple in `api/app.py:create_app`. Add a case to
   `tests/api/test_api.py` if routes there are covered.
5. **Contract** `make api-types` (regenerates `frontend/openapi.json` + `src/api/schema.d.ts`).
   Prefer a pydantic `response_model` on the route so the React side gets real types.
6. **React page** (the default UI): hook in `frontend/src/api/hooks.ts` (POST → job id →
   poll `/jobs/{id}` with `refetchInterval`), page `frontend/src/pages/<Name>.tsx`, add it to
   `NAV` and `<Routes>` in `src/App.tsx`. Reference: `pages/RunDetail.tsx`. Follow
   `.claude/rules/frontend.md` (IST via `lib/format.ts`, no bare fetch).
7. **Streamlit** (only while it is still kept in parity) `backtestlab/dashboard/views/<name>.py` `backtestlab/dashboard/views/<name>.py` exposing `render()`, calling the API via
   `get_api()`; charts in `dashboard/charts.py`, colours in `theme.py`. Register an `st.Page` in
   `dashboard/app.py`.
8. Checks: `test-runner` agent on the new files (it also runs `web-check` for frontend/);
   `lookahead-auditor` agent on the service.
9. Visual check: start the `api` and `web` launch configs and open `http://localhost:5173/<route>`.
10. Report: endpoint, page URL, rules summary, what is not verified.

> Any page that runs a strategy on a group must offer a strategy picker (with params) and optional From / To year: follow `.claude/rules/strategy-pages.md` and `services/trend_options.py`.
