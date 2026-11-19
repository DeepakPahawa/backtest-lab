"""The ``store`` data source: reads candles back from the local Parquet store."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import pandas as pd
from pydantic import Field

from backtestlab.core.bars import BarValidationError, validate_bars
from backtestlab.core.enums import Exchange
from backtestlab.core.interfaces import DataSource, Params
from backtestlab.core.models import Instrument
from backtestlab.core.registry import register_data_source
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.instruments import InstrumentMaster
from backtestlab.data.store import ParquetStore
from backtestlab.log import get_logger

log = get_logger(__name__)


class StoreSourceParams(Params):
    on_invalid: Literal["drop", "raise"] = Field(
        default="drop", description="What to do with bars that break the bar-frame contract"
    )


@register_data_source("store")
class StoreDataSource(DataSource[StoreSourceParams]):
    """Candles already downloaded to the local Parquet store."""

    params_model = StoreSourceParams

    def __init__(
        self, params: StoreSourceParams | None = None, *, store: ParquetStore | None = None
    ) -> None:
        super().__init__(params)
        if store is None:
            from backtestlab.settings import get_settings

            settings = get_settings()
            store = ParquetStore(settings.candles_dir, MetaDB(settings.database_path))
        self.store = store

    def get_instruments(self, exchange: Exchange | None = None) -> list[Instrument]:
        """Instruments that have stored candles, plus the current master if synced."""
        stored = {s.instrument.key: s.instrument for s in self.store.list_series()}
        master = {i.key: i for i in InstrumentMaster(self.store.meta).list(exchange)}
        merged = {**master, **stored}
        return [i for i in merged.values() if exchange is None or i.exchange is exchange]

    def get_history(
        self, instrument: Instrument, timeframe: Timeframe, start: datetime, end: datetime
    ) -> pd.DataFrame:
        df = self.store.read(instrument, timeframe, start, end)
        try:
            return validate_bars(df)
        except BarValidationError:
            if self.params.on_invalid == "raise":
                raise
        bad = _invalid_mask(df)
        log.warning("dropping_invalid_bars", key=instrument.key, rows=int(bad.sum()))
        return validate_bars(df[~bad])

    def supports(self, timeframe: Timeframe) -> bool:
        return True


def _invalid_mask(df: pd.DataFrame) -> pd.Series:
    ohlc = df[["open", "high", "low", "close"]]
    body_hi = ohlc[["open", "close"]].max(axis=1)
    body_lo = ohlc[["open", "close"]].min(axis=1)
    return (
        ohlc.isna().any(axis=1)
        | (ohlc <= 0).any(axis=1)
        | (df["high"] < body_hi)
        | (df["low"] > body_lo)
        | (df["volume"] < 0)
    )


__all__ = ["StoreDataSource"]
