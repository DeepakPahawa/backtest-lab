"""Universe spec + resolver, including the phase-3 acceptance cases."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from backtestlab.core.enums import Exchange, OptionType, Segment
from backtestlab.data.db import MetaDB
from backtestlab.data.instruments import InstrumentMaster
from backtestlab.data.sector_map import Constituent, SectorMap
from backtestlab.data.store import ParquetStore
from backtestlab.data.universe import (
    StoreBars,
    UniverseResolver,
    UniverseSpec,
    UnknownUniverseError,
    load_universe,
    resolve_universe,
)
from backtestlab.tests.data.universe_fixtures import (
    BANKS,
    IT,
    MONTHLY,
    NO_FNO,
    ON,
    build_master,
    write_daily,
)


@pytest.fixture
def umaster(db: MetaDB) -> InstrumentMaster:
    return build_master(db)


@pytest.fixture
def sectors(db: MetaDB) -> SectorMap:
    sm = SectorMap(db)
    sm.ensure_seeded()  # bundled NSE snapshot, as_of 2026-11-19
    return sm


@pytest.fixture
def resolver(
    umaster: InstrumentMaster, sectors: SectorMap, store: ParquetStore, tmp_path: Path
) -> UniverseResolver:
    return UniverseResolver(umaster, sectors, bars=StoreBars(store), data_dir=tmp_path)


SPEC_YAML = """
universe:
  segment: EQUITY            # EQUITY | FUTURES | OPTIONS | INDEX
  exchange: NSE
  include:
    industries: ["Information Technology"]
    indices: ["NIFTY 500"]
    symbols: []
  exclude: { symbols: ["YESBANK"] }
  filters: { min_avg_volume: 100000, min_price: 50 }
"""


def test_spec_yaml_roundtrip() -> None:
    spec = UniverseSpec.from_yaml(SPEC_YAML)
    assert spec.segment is Segment.EQUITY
    assert spec.include.indices == ["NIFTY 500"]
    assert spec.filters.min_avg_volume == 100000
    again = UniverseSpec.from_yaml(spec.to_yaml())
    assert again == spec
    assert (
        UniverseSpec.from_dict({"segment": "futures", "exchange": "nfo"}).exchange is Exchange.NSE
    )
    assert UniverseSpec.from_dict({"include": {"symbols": "TCS"}}).include.symbols == ["TCS"]


def test_spec_validation() -> None:
    with pytest.raises(ValidationError, match="needs include"):
        UniverseSpec.from_dict({"segment": "EQUITY"})
    with pytest.raises(ValidationError, match="extra"):
        UniverseSpec.from_dict({"include": {"symbols": ["X"]}, "colour": "red"})
    with pytest.raises(ValidationError, match="Bad strike"):
        UniverseSpec.from_dict({"segment": "OPTIONS", "options": {"strikes": ["OTM9"]}})
    with pytest.raises(ValidationError, match="INDEX"):
        UniverseSpec.from_dict({"segment": "INDEX", "include": {"industries": ["IT"]}})


# --------------------------------------------------------------------------- acceptance


def test_it_stocks_in_nifty_500(resolver: UniverseResolver) -> None:
    spec = UniverseSpec.from_dict(
        {"include": {"indices": ["NIFTY 500"], "industries": ["Information Technology"]}}
    )
    res = resolver.resolve(spec, ON)
    syms = {i.tradingsymbol for i in res.instruments}
    assert syms == set(IT)  # every IT stock in our master is a NIFTY 500 IT constituent
    assert all(i.segment is Segment.EQUITY and i.exchange is Exchange.NSE for i in res.instruments)
    assert {i.industry for i in res.instruments} == {"Information Technology"}
    # NIFTY 500 IT names missing from this small master are reported, not dropped silently
    assert "AFFLE" in res.skipped
    assert "not listed" in res.skipped["AFFLE"]
    assert not set(res.skipped) & {"HDFCBANK", "MARUTI"}  # other industries never considered


def test_nifty_bank_futures_near_month(resolver: UniverseResolver) -> None:
    spec = UniverseSpec.from_dict(
        {
            "segment": "FUTURES",
            "include": {"indices": ["NIFTY BANK"]},
            "futures": {"expiry": "near"},
        }
    )
    res = resolver.resolve(spec, ON)
    assert {i.underlying for i in res.instruments} == set(BANKS) - NO_FNO
    assert all(i.segment is Segment.FUTURES and i.exchange is Exchange.NFO for i in res.instruments)
    assert {i.expiry for i in res.instruments} == {MONTHLY[0]}
    assert {i.lot_size for i in res.instruments} == {500}
    assert set(res.skipped) == NO_FNO
    hdfc = next(i for i in res.items if i.underlying == "HDFCBANK")
    assert hdfc.instrument.tradingsymbol == "HDFCBANK26NOVFUT"
    assert hdfc.instrument.industry == "Financial Services"
    assert hdfc.detail["roll_on"] == MONTHLY[0]


def test_banknifty_atm_ce_weekly(resolver: UniverseResolver, store: ParquetStore) -> None:
    idx = resolver.master.get(Exchange.NSE, "NIFTY BANK")
    write_daily(store, idx, close=52_340.0, volume=0)
    spec = UniverseSpec.from_dict(
        {
            "segment": "OPTIONS",
            "include": {"symbols": ["BANKNIFTY"]},
            "options": {"expiry": "weekly", "strikes": ["ATM"], "option_types": ["CE"]},
        }
    )
    res = resolver.resolve(spec, ON)
    assert len(res) == 1
    (c,) = res.instruments
    assert (c.tradingsymbol, c.strike, c.option_type, c.expiry, c.lot_size) == (
        "BANKNIFTY26NOV52300CE",
        52300.0,
        OptionType.CE,
        MONTHLY[0],
        30,
    )
    assert res.items[0].detail == {"spot": 52_340.0, "atm_strike": 52300.0, "offset": 0}
    # BANKNIFTY has only monthly expiries now; the resolver says so instead of failing
    assert any("no weekly expiries" in n for n in res.notes)


# --------------------------------------------------------------------------- more behaviour


def test_options_strike_ladder_both_types_and_index_name(resolver: UniverseResolver) -> None:
    spec = UniverseSpec.from_dict(
        {
            "segment": "OPTIONS",
            "include": {"symbols": ["NIFTY"]},
            "options": {
                "expiry": "weekly",
                "expiry_offset": 1,
                "strikes": ["ATM-1", "ATM", "ATM+1"],
                "option_types": ["CE", "PE"],
                "underlying_price": 26_012,
            },
        }
    )
    res = resolver.resolve(spec, ON)
    assert {i.expiry for i in res.instruments} == {date(2026, 12, 1)}
    assert sorted({i.strike or 0.0 for i in res.instruments}) == [25950.0, 26000.0, 26050.0]
    assert len(res) == 6
    assert not res.notes
    # the index's own name works as an F&O underlying too
    by_name = spec.model_copy(
        update={"include": spec.include.model_copy(update={"symbols": ["NIFTY 50"]})}
    )
    assert resolver.resolve(by_name, ON).instruments == res.instruments


def test_options_without_price_are_skipped(resolver: UniverseResolver) -> None:
    spec = UniverseSpec.from_dict({"segment": "OPTIONS", "include": {"symbols": ["BANKNIFTY"]}})
    res = resolver.resolve(spec, ON)
    assert len(res) == 0
    assert "no underlying price" in res.skipped["BANKNIFTY"]


def test_continuous_and_rolled_futures(resolver: UniverseResolver) -> None:
    spec = UniverseSpec.from_dict(
        {
            "segment": "FUTURES",
            "include": {"symbols": ["BANKNIFTY"]},
            "futures": {"expiry": "continuous", "roll_days_before_expiry": 2, "roll_cost_bps": 2},
        }
    )
    (item,) = resolver.resolve(spec, ON).items
    assert item.instrument.tradingsymbol == "BANKNIFTY-CONT"
    assert item.instrument.expiry == MONTHLY[1]  # inside the 2-day roll window: December
    assert item.detail["contract"] == "BANKNIFTY26DECFUT"
    assert item.detail["roll_on"] == date(2026, 12, 24)


def test_all_futures_when_include_empty(resolver: UniverseResolver) -> None:
    spec = UniverseSpec.from_dict({"segment": "FUTURES", "exclude": {"symbols": ["NIFTY"]}})
    res = resolver.resolve(spec, ON)
    assert {i.underlying for i in res.items} == (set(BANKS) - NO_FNO) | {"BANKNIFTY"}


def test_filters_use_stored_daily_bars(resolver: UniverseResolver, store: ParquetStore) -> None:
    m = resolver.master
    write_daily(store, m.get(Exchange.NSE, "TCS"), close=3200, volume=2_000_000)
    write_daily(store, m.get(Exchange.NSE, "INFY"), close=1500, volume=50_000)
    write_daily(store, m.get(Exchange.NSE, "WIPRO"), close=40, volume=9_000_000)
    spec = UniverseSpec.from_dict(
        {
            "include": {"symbols": ["TCS", "INFY", "WIPRO", "HCLTECH"]},
            "filters": {"min_avg_volume": 100_000, "min_price": 50},
        }
    )
    res = resolver.resolve(spec, ON)
    assert [i.tradingsymbol for i in res.instruments] == ["TCS"]
    assert res.items[0].detail == {"close": 3200.0, "avg_volume": 2_000_000.0}
    assert "avg volume" in res.skipped["INFY"]
    assert "min_price" in res.skipped["WIPRO"]
    assert "no daily bars" in res.skipped["HCLTECH"]


def test_exclude_by_symbol_industry_and_index(resolver: UniverseResolver) -> None:
    base = {"indices": ["NIFTY BANK", "NIFTY IT"]}
    res = resolver.resolve(
        UniverseSpec.from_dict({"include": base, "exclude": {"symbols": ["YESBANK"]}}), ON
    )
    syms = {i.tradingsymbol for i in res.instruments}
    assert "YESBANK" not in syms
    assert "HDFCBANK" in syms
    assert "TCS" in syms
    res = resolver.resolve(
        UniverseSpec.from_dict({"include": base, "exclude": {"indices": ["NIFTY BANK"]}}), ON
    )
    assert {i.industry for i in res.instruments} == {"Information Technology"}
    res = resolver.resolve(
        UniverseSpec.from_dict(
            {"include": base, "exclude": {"industries": ["Information Technology"]}}
        ),
        ON,
    )
    assert {i.tradingsymbol for i in res.instruments} == set(BANKS)


def test_industry_without_index_and_macro_sector(resolver: UniverseResolver) -> None:
    res = resolver.resolve(
        UniverseSpec.from_dict({"include": {"industries": ["automobile & auto components"]}}), ON
    )
    assert {"MARUTI", "M&M", "EICHERMOT", "BAJAJ-AUTO"} <= {
        i.tradingsymbol for i in res.instruments
    }
    res = resolver.resolve(
        UniverseSpec.from_dict(
            {"include": {"indices": ["NIFTY 50"], "macro_sectors": ["Information Technology"]}}
        ),
        ON,
    )
    # WIPRO left the NIFTY 50; the bundled snapshot reflects that
    assert {i.tradingsymbol for i in res.instruments} == {"HCLTECH", "INFY", "TCS", "TECHM"}


def test_membership_history_used_for_past_dates(
    resolver: UniverseResolver, sectors: SectorMap
) -> None:
    sectors.load_constituents(
        "NIFTY BANK", [Constituent("HDFCBANK"), Constituent("YESBANK")], date(2020, 1, 1)
    )
    spec = UniverseSpec.from_dict({"include": {"indices": ["NIFTY BANK"]}})
    past = resolver.resolve(spec, date(2020, 6, 1))
    assert {i.tradingsymbol for i in past.instruments} == {"HDFCBANK", "YESBANK"}
    assert len(resolver.resolve(spec, ON)) == len(BANKS)


def test_index_segment(resolver: UniverseResolver) -> None:
    spec = UniverseSpec.from_dict(
        {"segment": "INDEX", "include": {"indices": ["nifty bank", "NIFTY IT", "NIFTY AUTO"]}}
    )
    res = resolver.resolve(spec, ON)
    assert [i.key for i in res.instruments] == ["NSE:NIFTY BANK", "NSE:NIFTY IT"]
    assert all(i.segment is Segment.INDEX for i in res.instruments)
    assert "NIFTY AUTO" in res.skipped


def test_symbol_list_file_fallback_and_unknown_index(
    resolver: UniverseResolver, tmp_path: Path
) -> None:
    (tmp_path / "universes").mkdir()
    (tmp_path / "universes" / "MYPICKS.txt").write_text("TCS\nINFY\n")
    res = resolver.resolve(UniverseSpec.from_dict({"include": {"indices": ["MYPICKS"]}}), ON)
    assert {i.tradingsymbol for i in res.instruments} == {"TCS", "INFY"}
    assert "symbol-list file" in res.notes[0]
    with pytest.raises(UnknownUniverseError, match="No constituents"):
        resolver.resolve(UniverseSpec.from_dict({"include": {"indices": ["NOPE 10"]}}), ON)


def test_delisted_stock_not_in_later_universe(db: MetaDB, sectors: SectorMap) -> None:
    from backtestlab.tests.data.universe_fixtures import FakeInstrumentsKite

    master = build_master(db)
    kite = FakeInstrumentsKite()
    kite.rows["NSE"] = [r for r in kite.rows["NSE"] if r["tradingsymbol"] != "YESBANK"]
    master.sync(kite, [Exchange.NSE], as_of=date(2026, 12, 10))
    spec = UniverseSpec.from_dict({"include": {"symbols": ["YESBANK"]}})
    r = UniverseResolver(master, sectors)
    assert len(r.resolve(spec, ON)) == 1
    assert "not listed" in r.resolve(spec, date(2026, 12, 15)).skipped["YESBANK"]


def test_resolve_universe_helper(
    umaster: InstrumentMaster, sectors: SectorMap, tmp_path: Path
) -> None:
    f = tmp_path / "u.yaml"
    f.write_text("universe:\n  include: {symbols: [TCS]}\n")
    assert [i.key for i in resolve_universe(f, umaster, sectors, ON).instruments] == ["NSE:TCS"]


# --------------------------------------------------------------------------- named lists


NEXT50 = [f"NXT{i:02d}" for i in range(50)]


@pytest.mark.parametrize("name", ["NIFTYNEXT50", "NIFTY NEXT 50", "nifty next 50", "NIFTYNXT50"])
def test_load_universe_falls_back_to_stored_snapshot(db: MetaDB, tmp_path: Path, name: str) -> None:
    sm = SectorMap(db)
    sm.load_constituents("NIFTY NEXT 50", [Constituent("OLD1")], date(2025, 1, 1))
    sm.load_constituents("NIFTY NEXT 50", [Constituent(s) for s in NEXT50], date(2026, 6, 1))
    assert load_universe(name, tmp_path, sm) == sorted(NEXT50)


def test_load_universe_multi_word_indices(db: MetaDB, tmp_path: Path) -> None:
    sm = SectorMap(db)
    sm.load_constituents("NIFTY BANK", [Constituent("HDFCBANK")], date(2026, 6, 1))
    sm.load_constituents("NIFTY MIDCAP 150", [Constituent("MID1")], date(2026, 6, 1))
    assert load_universe("NIFTYBANK", tmp_path, sm) == ["HDFCBANK"]
    assert load_universe("NIFTY_MIDCAP_150", tmp_path, sm) == ["MID1"]


def test_load_universe_prefers_symbol_list_file(db: MetaDB, tmp_path: Path) -> None:
    sm = SectorMap(db)
    sm.load_constituents("NIFTY NEXT 50", [Constituent(s) for s in NEXT50], date(2026, 6, 1))
    (tmp_path / "universes").mkdir()
    (tmp_path / "universes" / "NIFTYNEXT50.txt").write_text("# mine\nabc\n")
    assert load_universe("NIFTYNEXT50", tmp_path, sm) == ["ABC"]


def test_load_universe_unknown_without_snapshot(tmp_path: Path) -> None:
    with pytest.raises(UnknownUniverseError, match="universe sync"):
        load_universe("NIFTYNEXT50", tmp_path)
