from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from backtestlab.data.db import MetaDB
from backtestlab.data.sector_map import (
    SOURCE_BUNDLED,
    SOURCE_MANUAL,
    Constituent,
    SectorMap,
    SectorMapError,
    Taxonomy,
    canonical_index_name,
    find_index,
    index_key,
    norm_label,
    parse_index_csv,
    parse_overrides,
)

CSV = """Company Name,Industry,Symbol,Series,ISIN Code
Tata Consultancy Services Ltd.,Information Technology,TCS,EQ,INE467B01029
Infosys Ltd.,Information Technology,INFY,EQ,INE009A01021
HDFC Bank Ltd.,Financial Services,HDFCBANK,EQ,INE040A01034
"""


@pytest.fixture
def sm(db: MetaDB) -> SectorMap:
    return SectorMap(db)


def test_parse_index_csv() -> None:
    rows = parse_index_csv("﻿" + CSV)
    assert [r.symbol for r in rows] == ["TCS", "INFY", "HDFCBANK"]
    assert rows[0].industry == "Information Technology"
    assert rows[0].isin == "INE467B01029"
    assert rows[0].company == "Tata Consultancy Services Ltd."


def test_parse_rejects_html_page() -> None:
    # NSE answers unknown file names with an HTML page and status 200
    with pytest.raises(SectorMapError, match="no Symbol column"):
        parse_index_csv("<!DOCTYPE html>\n<html><head></head></html>")


def test_index_names_normalise() -> None:
    assert index_key("Nifty Bank") == index_key("NIFTYBANK") == "NIFTYBANK"
    assert canonical_index_name("nifty fin service") == "NIFTY FINANCIAL SERVICES"
    assert canonical_index_name("niftybank") == "NIFTY BANK"
    d = find_index("BANKNIFTY")
    assert d is not None
    assert d.kite_symbol == "NIFTY BANK"
    assert d.fno == "BANKNIFTY"
    assert canonical_index_name("MY CUSTOM 30") == "MY CUSTOM 30"


def test_taxonomy_maps_every_nse_industry_in_bundled_snapshot(sm: SectorMap) -> None:
    sm.load_bundled()
    labels = sm.labels("industry")
    assert "Information Technology" in labels
    missing = [i for i in labels if Taxonomy.load().macro_for(i) is None]
    assert missing == []
    assert norm_label("Metals & Mining") == norm_label("metals and mining")


def test_bundled_seed_once(sm: SectorMap) -> None:
    assert sm.ensure_seeded() is True
    assert sm.ensure_seeded() is False
    m = sm.members("NIFTY 500")
    assert m is not None
    assert len(m.symbols) >= 490
    snaps = sm.snapshots("NIFTY BANK")
    assert snaps[0]["source"] == SOURCE_BUNDLED
    c = sm.classification("TCS")
    assert c is not None
    assert (c.industry, c.sector, c.macro_sector) == (
        "Information Technology",
        "Information Technology",
        "Information Technology",
    )
    assert sm.classification("MARUTI").macro_sector == "Consumer Discretionary"  # type: ignore[union-attr]


def test_membership_history_and_survivorship_note(sm: SectorMap) -> None:
    sm.load_constituents(
        "NIFTY IT", [Constituent("TCS"), Constituent("MINDTREE")], date(2022, 6, 1)
    )
    sm.load_constituents("NIFTY IT", [Constituent("TCS"), Constituent("LTIM")], date(2023, 1, 2))

    assert sm.members("NIFTY IT", date(2022, 12, 1)).symbols == ["MINDTREE", "TCS"]  # type: ignore[union-attr]
    later = sm.members("Nifty IT", date(2024, 1, 1))
    assert later is not None
    assert later.symbols == ["LTIM", "TCS"]
    assert later.notes == []
    assert later.as_of == date(2023, 1, 2)

    early = sm.members("NIFTY IT", date(2020, 1, 1))
    assert early is not None
    assert early.as_of == date(2022, 6, 1)
    assert "survivorship" in early.notes[0]
    assert sm.members("NIFTY MEDIA") is None


def test_reload_same_day_replaces_snapshot(sm: SectorMap) -> None:
    day = date(2024, 1, 1)
    sm.load_constituents("NIFTY IT", [Constituent("TCS"), Constituent("INFY")], day)
    sm.load_constituents("NIFTY IT", [Constituent("TCS")], day)
    assert sm.members("NIFTY IT", day).symbols == ["TCS"]  # type: ignore[union-attr]


def test_classification_as_of(sm: SectorMap) -> None:
    sm.load_constituents(
        "NIFTY 500", [Constituent("ITC", industry="Fast Moving Consumer Goods")], date(2023, 1, 1)
    )
    sm.load_constituents(
        "NIFTY 500", [Constituent("ITC", industry="Diversified")], date(2025, 1, 1)
    )
    assert sm.classification("ITC", date(2024, 6, 1)).industry == "Fast Moving Consumer Goods"  # type: ignore[union-attr]
    assert sm.classification("ITC", date(2025, 6, 1)).industry == "Diversified"  # type: ignore[union-attr]
    # before any record: the earliest one
    assert sm.classification("ITC", date(2020, 1, 1)).industry == "Fast Moving Consumer Goods"  # type: ignore[union-attr]


def test_overrides_overlay_field_by_field(sm: SectorMap, tmp_path: Path) -> None:
    sm.load_constituents("NIFTY BANK", parse_index_csv(CSV), date(2026, 1, 1))
    f = tmp_path / "ov.yaml"
    f.write_text(
        "overrides:\n"
        "  HDFCBANK: {industry: Private Sector Bank}\n"
        "  NEWCO: {industry: Widgets, sector: Industrials, as_of: 2026-06-01}\n"
    )
    assert sm.import_overrides(f) == 2
    c = sm.classification("HDFCBANK", date(2026, 2, 1))
    assert c is not None
    assert c.industry == "Private Sector Bank"
    assert c.sector == "Financial Services"  # untouched by the override
    assert c.isin == "INE040A01034"
    assert c.sources == ("nse_index", SOURCE_MANUAL)
    assert sm.classification("NEWCO", date(2026, 5, 1)) is None
    assert sm.classification("NEWCO", date(2026, 7, 1)).sector == "Industrials"  # type: ignore[union-attr]


def test_overrides_csv_and_errors(tmp_path: Path) -> None:
    f = tmp_path / "ov.csv"
    f.write_text("symbol,industry,as_of\ntcs,IT Services,\nwipro,IT Services,2025-01-01\n")
    rows = parse_overrides(f)
    assert [(r.symbol, r.industry, r.as_of) for r in rows] == [
        ("TCS", "IT Services", "0001-01-01"),
        ("WIPRO", "IT Services", "2025-01-01"),
    ]
    bad = tmp_path / "bad.yaml"
    bad.write_text("TCS: {colour: blue}\n")
    with pytest.raises(SectorMapError, match="unknown field"):
        parse_overrides(bad)


def test_symbols_matching_and_typo_hint(sm: SectorMap) -> None:
    sm.load_constituents("NIFTY 50", parse_index_csv(CSV), date(2026, 1, 1))
    assert sm.symbols_matching(industries=["information technology"]) == {"TCS", "INFY"}
    assert sm.symbols_matching(macro_sectors=["Financial Services"]) == {"HDFCBANK"}
    with pytest.raises(SectorMapError, match="Did you mean: Information Technology"):
        sm.symbols_matching(industries=["Informaton Technology"])
