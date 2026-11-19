"""The ``files`` data source: CSV / Parquet candles from another vendor.

Use it for history Kite cannot provide, chiefly expired option contracts. Files live under
``root`` following ``pattern`` (default ``{exchange}/{symbol}/{timeframe}``) with a ``.parquet``
or ``.csv`` extension, e.g. ``NFO/NIFTY24NOV24000CE/1min.csv``. Columns are matched
case-insensitively; the timestamp may be called ``timestamp``, ``datetime``, ``date`` or
``time`` (or ``date`` + ``time`` columns), and ``column_map`` renames anything else
(``{"Open Interest": "oi"}``). Naive timestamps are read in ``timezone``.

An optional ``instruments.csv`` in ``root`` with Kite's instrument-dump columns supplies the
instrument master for :meth:`get_instruments`. ``backtestlab data import`` copies files into the
local store.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import Field

from backtestlab.core.enums import Exchange
from backtestlab.core.interfaces import DataSource, Params
from backtestlab.core.market import IST_NAME
from backtestlab.core.models import Instrument
from backtestlab.core.registry import register_data_source
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.instruments import map_kite_instrument
from backtestlab.data.store import normalize_bars
from backtestlab.data.timeutil import as_ist

TIMESTAMP_NAMES = ("timestamp", "datetime", "date_time", "date", "time")


class FileSourceParams(Params):
    root: str = Field(default=".", description="Directory holding the files")
    pattern: str = Field(
        default="{exchange}/{symbol}/{timeframe}",
        description="Path under root, without extension; fields exchange, symbol, timeframe",
    )
    timezone: str = Field(default=IST_NAME, description="Timezone of naive timestamps")
    column_map: dict[str, str] = Field(default_factory=dict, description="Vendor -> our column")


def read_bar_file(
    path: str | Path, *, column_map: dict[str, str] | None = None, timezone: str = IST_NAME
) -> pd.DataFrame:
    """Read one vendor CSV / Parquet file into a store-shaped bar frame."""
    path = Path(path)
    raw = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    if column_map:
        raw = raw.rename(columns=column_map)
    raw = raw.rename(columns={c: str(c).strip().lower() for c in raw.columns})
    raw = raw.rename(columns={"open interest": "oi", "openinterest": "oi", "vol": "volume"})
    ts: object
    if isinstance(raw.index, pd.DatetimeIndex):
        ts = raw.index
    elif "date" in raw.columns and "time" in raw.columns:
        ts = pd.to_datetime(raw["date"].astype(str) + " " + raw["time"].astype(str))
    else:
        name = next((c for c in TIMESTAMP_NAMES if c in raw.columns), None)
        if name is None:
            raise ValueError(f"{path}: no timestamp column (tried {', '.join(TIMESTAMP_NAMES)})")
        ts = pd.to_datetime(raw[name])
    idx = pd.DatetimeIndex(ts)
    idx = idx.tz_localize(timezone) if idx.tz is None else idx
    raw = raw.drop(columns=[c for c in TIMESTAMP_NAMES if c in raw.columns])
    raw.index = idx.tz_convert(IST_NAME)
    return normalize_bars(raw)


@register_data_source("files")
class FileDataSource(DataSource[FileSourceParams]):
    """CSV/Parquet candles from another vendor (e.g. expired options history)."""

    params_model = FileSourceParams

    def path_for(self, instrument: Instrument, timeframe: Timeframe) -> Path | None:
        stem = Path(self.params.root) / self.params.pattern.format(
            exchange=instrument.exchange.value,
            symbol=instrument.tradingsymbol,
            timeframe=timeframe.value,
            segment=instrument.segment.value,
        )
        for ext in (".parquet", ".csv"):
            p = stem.with_name(stem.name + ext)
            if p.exists():
                return p
        return None

    def get_instruments(self, exchange: Exchange | None = None) -> list[Instrument]:
        master = Path(self.params.root) / "instruments.csv"
        if not master.exists():
            return []
        frame = pd.read_csv(master, dtype=str, keep_default_na=False)
        rows: list[dict[str, Any]] = [
            {str(k): v for k, v in r.items()} for r in frame.to_dict("records")
        ]
        out = [i for i in (map_kite_instrument(r) for r in rows) if i is not None]
        return [i for i in out if exchange is None or i.exchange is exchange]

    def get_history(
        self, instrument: Instrument, timeframe: Timeframe, start: datetime, end: datetime
    ) -> pd.DataFrame:
        path = self.path_for(instrument, timeframe)
        if path is None:
            raise FileNotFoundError(
                f"No file for {instrument.key} {timeframe.value} under {self.params.root}"
            )
        df = read_bar_file(path, column_map=self.params.column_map, timezone=self.params.timezone)
        df = df[(df.index >= as_ist(start)) & (df.index <= as_ist(end))]
        return df.drop(columns="oi") if df["oi"].isna().all() else df
