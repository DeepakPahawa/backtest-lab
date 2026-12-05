"""Fail unless the packages that must stay well tested meet their coverage floor.

    uv run pytest --cov && uv run python scripts/check_coverage.py

Reads ``.coverage`` (written by pytest-cov). Statement coverage of production code only (tests
and Alembic revisions are omitted in ``[tool.coverage.run]``).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

FLOORS = {
    "backtestlab/core/": 85.0,
    "backtestlab/engine/": 85.0,
    "backtestlab/indicators/": 85.0,
    "backtestlab/patterns/": 85.0,
    "backtestlab/": 85.0,  # everything
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "cov.json"
        subprocess.run([sys.executable, "-m", "coverage", "json", "-q", "-o", str(out)], check=True)
        files = json.loads(out.read_text())["files"]
    failed = False
    for prefix, floor in FLOORS.items():
        stmts = sum(
            f["summary"]["num_statements"] for p, f in files.items() if p.startswith(prefix)
        )
        hit = sum(f["summary"]["covered_lines"] for p, f in files.items() if p.startswith(prefix))
        pct = 100.0 * hit / stmts if stmts else 0.0
        ok = pct >= floor
        failed |= not ok
        label = prefix.removeprefix("backtestlab/").rstrip("/") or "all"
        mark = "ok  " if ok else "FAIL"
        print(f"{mark} {label:<12} {pct:5.1f}%  (floor {floor:.0f}%, {stmts} statements)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
