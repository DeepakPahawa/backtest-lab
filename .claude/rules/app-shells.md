---
paths:
  - "backtestlab/api/**"
  - "backtestlab/cli/**"
  - "backtestlab/dashboard/**"
  - "backtestlab/services/**"
---
# services/ and the shells (api, cli, dashboard)

- Logic lives in `services/` (one function per use case, pydantic request model). API routes,
  Typer commands and Streamlit views only parse input, call the service, render output.
- The dashboard talks to the API through `dashboard/client.py` (`get_api()`), not to services.
- Long API work is a job polled at `/jobs/{id}` (`api/jobs.py`).
- New router → add to the tuple in `api/app.py:create_app`; new page → `st.Page` list in
  `dashboard/app.py`. Use `/feature-slice` for the full recipe.
- Charts go in `dashboard/charts.py`, colours in `dashboard/theme.py`; money via `state.inr`.
