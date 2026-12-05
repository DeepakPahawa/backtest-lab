"""``backtestlab api`` / ``backtestlab dashboard``: run the HTTP API and the Streamlit UI."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer

from backtestlab.cli.common import fail

api_app = typer.Typer(help="The HTTP API (FastAPI).", no_args_is_help=True)
DASHBOARD_THEME = {
    "base": "dark",
    "primaryColor": "#34d399",
    "backgroundColor": "#020617",
    "secondaryBackgroundColor": "#0f172a",
    "textColor": "#e2e8f0",
    "font": "monospace",
}

dashboard_app = typer.Typer(help="The Streamlit dashboard.", no_args_is_help=True)


@api_app.command("serve")
def serve(
    host: Annotated[str, typer.Option(help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port.")] = 8000,
    reload: Annotated[bool, typer.Option(help="Auto-reload on code changes (dev).")] = False,
) -> None:
    """Serve the API; interactive docs at /docs. Background jobs run in worker processes."""
    import uvicorn

    uvicorn.run("backtestlab.api.app:app", host=host, port=port, reload=reload)


@dashboard_app.command("serve")
def dashboard(
    api_url: Annotated[
        str, typer.Option("--api-url", help="Where the API runs.")
    ] = "http://127.0.0.1:8000",
    port: Annotated[int, typer.Option(help="Dashboard port.")] = 8501,
    host: Annotated[
        str, typer.Option(help="Bind address (0.0.0.0 inside a container).")
    ] = "127.0.0.1",
    headless: Annotated[
        bool, typer.Option("--headless", help="Do not open a browser (and never prompt).")
    ] = False,
) -> None:
    """Open the dashboard (needs the API running, and `uv sync --extra dashboard`)."""
    try:
        import streamlit  # noqa: F401
    except ImportError:
        fail("Streamlit is not installed: run `uv sync --extra dashboard`")
    app = Path(__file__).resolve().parent.parent / "dashboard" / "app.py"
    env = {**os.environ, "BACKTESTLAB_API_URL": api_url}
    cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(port)]
    cmd += ["--server.address", host]
    cmd += ["--server.headless", str(headless).lower(), "--browser.gatherUsageStats", "false"]
    for key, value in DASHBOARD_THEME.items():  # dark slate + emerald, as in the fii-tracker UI
        cmd += [f"--theme.{key}", value]
    raise typer.Exit(subprocess.call(cmd, env=env))
