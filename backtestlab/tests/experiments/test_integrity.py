"""Guards against leakage and schema drift: IS runs never see OOS bars, universes resolve from
the sector map, and the migration matches the ORM models."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext

from backtestlab.cli.data_cmds import Ctx
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.sector_map import SectorMap
from backtestlab.engine.backtester import EngineConfig
from backtestlab.experiments.execute import DataProvider, WindowRunner
from backtestlab.experiments.spec import ExperimentSpec, SpecError, UniverseRef
from backtestlab.experiments.universes import resolve_universes
from backtestlab.experiments.windows import split_windows
from backtestlab.results.db import head_revision, make_engine, upgrade
from backtestlab.results.schema import Base
from backtestlab.settings import get_settings
from backtestlab.tests.experiments.conftest import exp_env  # noqa: F401  (fixture)

SPEC = ExperimentSpec.from_yaml(
    """
experiment:
  name: leak
  start: 2022-06-01
  end: 2024-06-28
  strategies: [sma_crossover]
  universes: [{name: u, symbols: [TCS]}]
  split: {oos_start: 2023-10-02}
"""
)


def test_in_sample_runs_never_trade_past_the_oos_start(exp_env: Path) -> None:  # noqa: F811
    ctx = Ctx(get_settings())
    is_w, oos_w = split_windows(SPEC)
    item = DataProvider(ctx, "NSE").load("TCS", (Timeframe.D1,), oos_w.end)
    assert item is not None
    runner = WindowRunner("sma_crossover", [item], Timeframe.D1, EngineConfig(), fast=False)
    params = {"fast": 5, "slow": 30, "ma": "sma"}
    is_run = runner.run(params, is_w)
    oos_run = runner.run(params, oos_w)
    assert len(is_run.trades) > 3
    assert len(oos_run.trades) > 1
    assert pd.to_datetime(is_run.trades["exit_time"], utc=True).max() < oos_w.start.tz_convert(
        "UTC"
    )
    # OOS trades start after the cut, even though indicators were warmed on earlier bars
    assert pd.to_datetime(oos_run.trades["entry_time"], utc=True).min() >= oos_w.start.tz_convert(
        "UTC"
    )


def test_changing_oos_bars_cannot_change_the_in_sample_result(exp_env: Path) -> None:  # noqa: F811
    ctx = Ctx(get_settings())
    is_w, oos_w = split_windows(SPEC)
    inst, frames = DataProvider(ctx, "NSE").load("TCS", (Timeframe.D1,), oos_w.end)  # type: ignore[misc]
    params = {"fast": 5, "slow": 30, "ma": "ema"}
    base = WindowRunner("sma_crossover", [(inst, frames)], Timeframe.D1, EngineConfig(), fast=False)
    before = base.run(params, is_w)
    wrecked = {}
    for tf, f in frames.items():
        g = f.copy()
        late = pd.DatetimeIndex(g["bar_end"]) > is_w.end
        for col in ("open", "high", "low", "close"):
            g.loc[late, col] = g.loc[late, col] * 7.0
        wrecked[tf] = g
    after = WindowRunner(
        "sma_crossover", [(inst, wrecked)], Timeframe.D1, EngineConfig(), fast=False
    ).run(params, is_w)
    pd.testing.assert_frame_equal(before.trades, after.trades)
    assert before.stats == after.stats


def test_universes_resolve_from_the_sector_map(exp_env: Path) -> None:  # noqa: F811
    ctx = Ctx(get_settings())
    sectors = SectorMap(ctx.db)
    data_dir = ctx.settings.data_dir
    on = date(2024, 6, 28)

    def one(**kw: object) -> list[str]:
        (u,) = resolve_universes([UniverseRef(**kw)], sectors, data_dir, on)
        return u.symbols

    it = one(index="NIFTY IT")
    assert {"TCS", "INFY"} <= set(it)
    assert one(index="NIFTY IT", max_symbols=3) == sorted(it)[:3]
    assert "TCS" not in one(index="NIFTY IT", exclude=["tcs"])
    assert one(symbols=["tcs", "infy"], name="x") == ["INFY", "TCS"]
    sectoral = resolve_universes([UniverseRef(each="sectoral_indices")], sectors, data_dir, on)
    names = {u.name for u in sectoral}
    assert {"NIFTY BANK", "NIFTY IT", "NIFTY PHARMA", "NIFTY AUTO"} <= names
    assert not names & {"NIFTY 50", "NIFTY 500", "NIFTY NEXT 50"}
    industries = resolve_universes(
        [UniverseRef(each="industries", of=["NIFTY 50"])], sectors, data_dir, on
    )
    assert len(industries) > 3
    assert all(u.symbols for u in industries)
    with pytest.raises(SpecError, match="Duplicate"):
        resolve_universes(
            [UniverseRef(name="a", symbols=["TCS"]), UniverseRef(name="a", symbols=["INFY"])],
            sectors,
            data_dir,
            on,
        )


def test_migration_matches_the_models(tmp_path: Path) -> None:
    engine = make_engine(f"sqlite:///{tmp_path / 'r.db'}")
    upgrade(engine)
    assert head_revision() == "0003"
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
    from alembic import command
    from sqlalchemy import inspect

    from backtestlab.results.db import alembic_config

    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0001")
    tables = inspect(engine).get_table_names()
    assert "experiments" not in tables
    assert "experiment_jobs" not in tables
    assert "backtest_runs" in tables
