"""Write the API's OpenAPI schema to frontend/openapi.json (the React app's typed contract).

Rules: built offline from ``create_app()`` (no server, no Kite, no network); keys sorted and
2-space indented so the file diffs cleanly. ``make api-types`` runs this, then regenerates
``frontend/src/api/schema.d.ts``; ``tests/api/test_openapi_snapshot.py`` fails when the
committed file no longer matches the routes.

Usage: uv run python scripts/export_openapi.py [OUT_PATH]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from backtestlab.api.app import create_app

DEFAULT_OUT = Path(__file__).resolve().parent.parent / "frontend" / "openapi.json"


def render() -> str:
    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    out.write_text(render(), encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
