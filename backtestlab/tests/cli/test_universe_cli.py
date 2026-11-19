"""``backtestlab universe ...`` against a fake instrument master and the bundled NSE snapshot."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.core.enums import Exchange
from backtestlab.data.db import MetaDB
from backtestlab.data.store import ParquetStore
from backtestlab.settings import get_settings
from backtestlab.tests.data.universe_fixtures import ON, build_master, write_daily

runner = CliRunner()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'store' / 'meta.db'}")
    monkeypatch.delenv("PLUGINS_DIR", raising=False)
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


@pytest.fixture
def synced(env: Path) -> Path:
    settings = get_settings()
    db = MetaDB(settings.database_path)
    master = build_master(db)
    write_daily(
        ParquetStore(settings.candles_dir, db),
        master.get(Exchange.NSE, "NIFTY BANK"),
        close=52_340.0,
        volume=0,
    )
    db.close()
    return env


def invoke(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def test_needs_master(env: Path) -> None:
    result = runner.invoke(app, ["universe", "show", "--symbol", "TCS"])
    assert result.exit_code == 1
    assert "instruments sync" in result.output


def test_industry(synced: Path) -> None:
    out = invoke("universe", "show", "--industry", "Automobile and Auto Components", "-d", str(ON))
    assert "NSE:MARUTI" in out
    assert "NSE:BAJAJ-AUTO" in out
    assert "Automobile and Auto Components" in out
    assert "NSE:TCS" not in out


def test_it_in_nifty_500_json_and_saved_spec(synced: Path) -> None:
    spec = synced / "it.yaml"
    out = invoke(
        "universe",
        "show",
        "--index",
        "NIFTY 500",
        "--industry",
        "Information Technology",
        "--exclude",
        "WIPRO",
        "-d",
        str(ON),
        "--json",
        "--save-spec",
        str(spec),
    )
    payload = json.loads(out[out.index("{") :])
    keys = {r["key"] for r in payload["instruments"]}
    assert {"NSE:TCS", "NSE:INFY", "NSE:KPITTECH"} <= keys
    assert "NSE:WIPRO" not in keys
    assert payload["spec"]["include"]["indices"] == ["NIFTY 500"]
    # the saved spec reproduces the same universe
    again = json.loads(
        (o := invoke("universe", "show", "--spec", str(spec), "-d", str(ON), "--json"))[
            o.index("{") :
        ]
    )
    assert {r["key"] for r in again["instruments"]} == keys


def test_nifty_bank_futures(synced: Path) -> None:
    out = invoke(
        "universe", "show", "--index", "NIFTY BANK", "--segment", "FUTURES", "-d", str(ON), "-v"
    )
    assert "NFO:HDFCBANK26NOVFUT" in out
    assert "2026-11-23" in out
    assert "12 futures instrument(s)" in out
    assert "skipped YESBANK" in out
    assert "--symbol BANKNIFTY" in out


def test_banknifty_atm_ce_weekly(synced: Path) -> None:
    out = invoke(
        "universe",
        "show",
        "--symbol",
        "BANKNIFTY",
        "--segment",
        "OPTIONS",
        "--expiry",
        "weekly",
        "--strikes",
        "ATM",
        "--type",
        "CE",
        "-d",
        str(ON),
    )
    assert "NFO:BANKNIFTY26NOV52300CE" in out
    assert "no weekly expiries" in out
    out = invoke(
        "universe",
        "show",
        "--symbol",
        "BANKNIFTY",
        "--segment",
        "OPTIONS",
        "--strikes",
        "ATM-1,ATM+1",
        "--type",
        "CE,PE",
        "--spot",
        "51000",
        "--expiry",
        "monthly",
        "--expiry-offset",
        "1",
        "-d",
        str(ON),
    )
    assert "NFO:BANKNIFTY26DEC50900PE" in out
    assert "NFO:BANKNIFTY26DEC51100CE" in out
    assert "4 options instrument(s)" in out


def test_continuous_future_with_roll(synced: Path) -> None:
    out = invoke(
        "universe",
        "show",
        "--symbol",
        "BANKNIFTY",
        "--segment",
        "FUTURES",
        "--expiry",
        "continuous",
        "--roll-days",
        "2",
        "-d",
        str(ON),
    )
    assert "NFO:BANKNIFTY-CONT" in out
    assert "BANKNIFTY26DECFUT" in out


def test_errors_are_clean(synced: Path) -> None:
    r = runner.invoke(app, ["universe", "show", "--industry", "Informaton Technology"])
    assert r.exit_code == 1
    assert "Did you mean" in r.output
    r = runner.invoke(app, ["universe", "show", "--symbol", "TCS", "--expiry", "near"])
    assert r.exit_code != 0
    assert "FUTURES or OPTIONS" in r.output


def test_indices_industries_import_overrides(synced: Path) -> None:
    out = invoke("universe", "indices", "NIFTY BANK")
    assert "nse_bundled" in out
    out = invoke("universe", "industries", "--index", "NIFTY IT")
    assert "Information Technology" in out
    csv = synced / "old.csv"
    csv.write_text(
        "Company Name,Industry,Symbol,Series,ISIN Code\nX,Information Technology,"
        "MINDTREE,EQ,INE018I01017\n"
    )
    assert "1 members" in invoke(
        "universe", "import", str(csv), "--index", "NIFTY IT", "--as-of", "2021-01-01"
    )
    out = invoke("universe", "indices", "NIFTY IT")
    assert "2021-01-01" in out
    assert "2026-11-19" in out
    ov = synced / "ov.yaml"
    ov.write_text("HDFCBANK: {industry: Private Sector Bank}\n")
    assert "1 override" in invoke("universe", "overrides", str(ov))
    out = invoke("universe", "show", "--industry", "Private Sector Bank", "-d", str(ON))
    assert "NSE:HDFCBANK" in out
    assert "1 equity instrument(s)" in out
