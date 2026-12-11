---
name: feature-slice
description: Build a new analysis or simulator end to end in backtest-lab — service + pydantic request, FastAPI route, Streamlit dashboard page, optional CLI/script, tests — following the BTST and ETF Top-N pattern. Use when the user wants a new page, simulation, scanner or report exposed in the app.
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
5. **Dashboard** `backtestlab/dashboard/views/<name>.py` exposing `render()`, calling the API via
   `get_api()`; charts in `dashboard/charts.py`, colours in `theme.py`. Register an `st.Page` in
   `dashboard/app.py`.
6. Checks: `test-runner` agent on the new files; `lookahead-auditor` agent on the service.
7. Visual check: start the `api` and `dashboard` launch configs and open `/<url_path>`.
8. Report: endpoint, page URL, rules summary, what is not verified.
