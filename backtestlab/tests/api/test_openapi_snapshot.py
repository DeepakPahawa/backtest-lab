"""The committed frontend/openapi.json must match the live routes (the React app's contract)."""

from __future__ import annotations

import importlib.util
from collections.abc import Iterator
from pathlib import Path

import pytest

from backtestlab.settings import get_settings

ROOT = Path(__file__).resolve().parents[3]
SNAPSHOT = ROOT / "frontend" / "openapi.json"
SCRIPT = ROOT / "scripts" / "export_openapi.py"


@pytest.fixture
def isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.skipif(not SNAPSHOT.exists(), reason="no frontend/ in this checkout")
@pytest.mark.usefixtures("isolated_settings")
def test_openapi_snapshot_is_current() -> None:
    spec = importlib.util.spec_from_file_location("export_openapi", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.render() == SNAPSHOT.read_text(encoding="utf-8"), (
        "API routes changed: run `make api-types` and commit frontend/openapi.json + schema.d.ts"
    )
