"""The domain layer must not depend on infrastructure."""

import ast
from pathlib import Path

import backtestlab.core

FORBIDDEN = {
    "kiteconnect",
    "sqlalchemy",
    "alembic",
    "duckdb",
    "fastapi",
    "starlette",
    "streamlit",
    "typer",
    "requests",
    "httpx",
    "pydantic_settings",
}
FORBIDDEN_INTERNAL = (
    "backtestlab.data",
    "backtestlab.engine",
    "backtestlab.results",
    "backtestlab.api",
    "backtestlab.cli",
    "backtestlab.dashboard",
    "backtestlab.settings",
)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_core_has_no_infrastructure_imports() -> None:
    core_dir = Path(backtestlab.core.__file__).parent
    offenders = []
    for py in core_dir.rglob("*.py"):
        for name in _imports(py):
            root = name.split(".")[0]
            if root in FORBIDDEN or name.startswith(FORBIDDEN_INTERNAL):
                offenders.append(f"{py.name}: {name}")
    assert not offenders, offenders
