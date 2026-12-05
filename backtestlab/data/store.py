"""Local candle storage: Parquet files, queried with DuckDB.

Layout under ``root`` (``settings.candles_dir``)::

    {exchange}/{segment}/{symbol}/{timeframe}.parquet          # 15min and up
    {exchange}/{segment}/{symbol}/{timeframe}/{year}.parquet   # 1/3/5/10-minute, by year

Every file has columns ``timestamp`` (tz-aware IST, bar open time), ``open, high, low, close,
volume, oi`` and the identity columns ``exchange, segment, symbol, timeframe`` so the DuckDB
``candles`` view is self-describing.

Writes are upserts: new bars are merged into the existing partition, de-duplicated on
``timestamp`` (the newest copy wins, so a partial bar fetched mid-session is replaced on the
next update), sorted and written atomically. Per-series metadata (range, row count, source,
price adjustment, applied corporate actions) lives in the ``series`` table of :class:`MetaDB`.
"""

from __future__ import annotations

import csv
import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from backtestlab.core.bars import OHLC_COLUMNS
from backtestlab.core.market import IST_NAME
from backtestlab.core.models import Instrument
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.timeutil import as_ist, ist_index, now_ist

if TYPE_CHECKING:
    import duckdb

BAR_COLUMNS: tuple[str, ...] = (*OHLC_COLUMNS, "volume", "oi")
ID_COLUMNS: tuple[str, ...] = ("exchange", "segment", "symbol", "timeframe")
YEAR_PARTITIONED: frozenset[Timeframe] = frozenset(
    {Timeframe.M1, Timeframe.M3, Timeframe.M5, Timeframe.M10}
)

SAMPLE_SOURCE = "sample"
"""``series.source`` of generated demo data (``backtestlab sample load``). A real fetch of the
same symbol replaces it instead of merging with it."""

Adjustment = Literal["vendor", "raw", "back_adjusted"]
"""``vendor``: as delivered by the source (Kite applies its own split/bonus adjustment);
``raw``: known unadjusted (e.g. a vendor import); ``back_adjusted``: adjusted here from a
corporate-actions CSV."""


def _safe(part: str) -> str:
    return part.replace("/", "_").replace("\\", "_")


def normalize_bars(df: pd.DataFrame) -> pd.DataFrame:
    """A store-shaped frame: IST ``DatetimeIndex`` named ``timestamp``, float bar columns
    (``oi`` optional), sorted, de-duplicated on timestamp (last copy wins)."""
    if "timestamp" in df.columns:
        df = df.set_index("timestamp")
    elif "date" in df.columns:
        df = df.set_index("date")
    out = pd.DataFrame(index=ist_index(df.index))
    out.index.name = "timestamp"
    for col in BAR_COLUMNS:
        if col in df.columns:
            out[col] = pd.to_numeric(df[col].to_numpy(), errors="coerce").astype("float64")
        elif col == "volume":
            out[col] = 0.0
    if "oi" not in out.columns:
        out["oi"] = np.nan
    out = out[~out.index.duplicated(keep="last")]
    return out.sort_index()


@dataclass(frozen=True)
class SeriesInfo:
    key: str
    timeframe: Timeframe
    instrument: Instrument
    source: str
    continuous: bool
    adjustment: str
    applied_actions: tuple[str, ...]
    requested_from: datetime | None
    first_ts: datetime | None
    last_ts: datetime | None
    rows: int
    updated_at: datetime | None = None
    """When the series was last written; tells whether the last bar was still forming."""


class ParquetStore:
    """Implements :class:`backtestlab.core.interfaces.CandleStore`."""

    def __init__(self, root: str | Path, meta: MetaDB) -> None:
        self.root = Path(root)
        self.meta = meta

    # ---------------------------------------------------------------- paths

    def series_dir(self, instrument: Instrument) -> Path:
        return (
            self.root
            / instrument.exchange.value
            / instrument.segment.value
            / _safe(instrument.tradingsymbol)
        )

    def files(self, instrument: Instrument, timeframe: Timeframe) -> list[Path]:
        d = self.series_dir(instrument)
        if timeframe in YEAR_PARTITIONED:
            return sorted((d / timeframe.value).glob("*.parquet"))
        f = d / f"{timeframe.value}.parquet"
        return [f] if f.exists() else []

    def _partition_path(self, instrument: Instrument, timeframe: Timeframe, year: int) -> Path:
        d = self.series_dir(instrument)
        if timeframe in YEAR_PARTITIONED:
            return d / timeframe.value / f"{year}.parquet"
        return d / f"{timeframe.value}.parquet"

    # ---------------------------------------------------------------- write

    def write(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        bars: pd.DataFrame,
        *,
        source: str = "kite",
        continuous: bool = False,
        requested_from: datetime | None = None,
        adjustment: Adjustment | None = None,
    ) -> int:
        """Upsert ``bars``; return the number of bars written (after de-duplication)."""
        df = normalize_bars(bars)
        if not df.empty:
            if timeframe in YEAR_PARTITIONED:
                groups: Iterable[tuple[Any, pd.DataFrame]] = df.groupby(
                    pd.DatetimeIndex(df.index).year
                )
            else:
                groups = [(0, df)]
            for year, part in groups:
                self._merge_into(
                    self._partition_path(instrument, timeframe, int(year)),
                    instrument,
                    timeframe,
                    part,
                )
        self._record_series(
            instrument,
            timeframe,
            source=source,
            continuous=continuous,
            requested_from=requested_from,
            adjustment=adjustment,
        )
        return len(df)

    def _merge_into(
        self, path: Path, instrument: Instrument, timeframe: Timeframe, part: pd.DataFrame
    ) -> None:
        if path.exists():
            existing = _read_file(path)
            part = pd.concat([existing, part])
            part = part[~part.index.duplicated(keep="last")].sort_index()
        self._write_file(path, instrument, timeframe, part)

    def _write_file(
        self, path: Path, instrument: Instrument, timeframe: Timeframe, df: pd.DataFrame
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        frame = df.reset_index()
        frame["exchange"] = instrument.exchange.value
        frame["segment"] = instrument.segment.value
        frame["symbol"] = instrument.tradingsymbol
        frame["timeframe"] = timeframe.value
        table = pa.Table.from_pandas(
            frame[["timestamp", *BAR_COLUMNS, *ID_COLUMNS]], preserve_index=False
        )
        tmp = path.with_suffix(".parquet.tmp")
        pq.write_table(table, tmp, compression="zstd")
        os.replace(tmp, path)

    def replace_series(
        self, instrument: Instrument, timeframe: Timeframe, bars: pd.DataFrame
    ) -> None:
        """Overwrite every partition of a series with ``bars`` (used by back-adjustment)."""
        df = normalize_bars(bars)
        for f in self.files(instrument, timeframe):
            f.unlink()
        if timeframe in YEAR_PARTITIONED:
            for year, part in df.groupby(pd.DatetimeIndex(df.index).year):
                self._write_file(
                    self._partition_path(instrument, timeframe, int(str(year))),
                    instrument,
                    timeframe,
                    part,
                )
        elif not df.empty:
            self._write_file(
                self._partition_path(instrument, timeframe, 0), instrument, timeframe, df
            )

    def drop_series(self, instrument: Instrument, timeframe: Timeframe) -> None:
        """Delete a series' files and its metadata row (cached resamples go stale by
        fingerprint on their own)."""
        for f in self.files(instrument, timeframe):
            f.unlink()
        with self.meta.tx() as c:
            c.execute(
                "DELETE FROM series WHERE key = ? AND timeframe = ?",
                (instrument.key, timeframe.value),
            )

    # ---------------------------------------------------------------- read

    def read(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> pd.DataFrame:
        """Stored bars in ``[start, end]``; ``oi`` is dropped when the series has none."""
        files = self.files(instrument, timeframe)
        if timeframe in YEAR_PARTITIONED:
            lo = as_ist(start).year if start else None
            hi = as_ist(end).year if end else None
            files = [
                f
                for f in files
                if (lo is None or int(f.stem) >= lo) and (hi is None or int(f.stem) <= hi)
            ]
        if not files:
            return _empty_frame()
        df = pd.concat([_read_file(f) for f in files]).sort_index()
        if start is not None:
            df = df[df.index >= pd.Timestamp(as_ist(start))]
        if end is not None:
            df = df[df.index <= pd.Timestamp(as_ist(end))]
        if df["oi"].isna().all():
            df = df.drop(columns="oi")
        return df

    def available_range(
        self, instrument: Instrument, timeframe: Timeframe
    ) -> tuple[datetime, datetime] | None:
        info = self.series_info(instrument.key, timeframe)
        if info is None or info.first_ts is None or info.last_ts is None:
            return None
        return info.first_ts, info.last_ts

    # ---------------------------------------------------------------- series metadata

    def _scan_range(
        self, instrument: Instrument, timeframe: Timeframe
    ) -> tuple[datetime | None, datetime | None, int]:
        files = self.files(instrument, timeframe)
        if not files:
            return None, None, 0
        rows = sum(pq.read_metadata(f).num_rows for f in files)
        first = _read_file(files[0], columns=["timestamp"]).index.min()
        last = _read_file(files[-1], columns=["timestamp"]).index.max()
        return first.to_pydatetime(), last.to_pydatetime(), rows

    def _record_series(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        *,
        source: str,
        continuous: bool,
        requested_from: datetime | None,
        adjustment: Adjustment | None,
        applied_actions: Sequence[str] | None = None,
    ) -> None:
        first, last, rows = self._scan_range(instrument, timeframe)
        prev = self.series_info(instrument.key, timeframe)
        req = requested_from
        if prev is not None and prev.requested_from is not None:
            req = min(prev.requested_from, req) if req else prev.requested_from
        with self.meta.tx() as c:
            c.execute(
                "INSERT INTO series (key, timeframe, instrument_json, source, continuous, "
                "adjustment, applied_actions, requested_from, first_ts, last_ts, rows, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (key, timeframe) DO UPDATE SET"
                " instrument_json = excluded.instrument_json, source = excluded.source,"
                " continuous = excluded.continuous, adjustment = excluded.adjustment,"
                " applied_actions = excluded.applied_actions,"
                " requested_from = excluded.requested_from, first_ts = excluded.first_ts,"
                " last_ts = excluded.last_ts, rows = excluded.rows,"
                " updated_at = excluded.updated_at",
                (
                    instrument.key,
                    timeframe.value,
                    instrument.model_dump_json(),
                    source,
                    int(continuous),
                    adjustment or (prev.adjustment if prev else "vendor"),
                    json.dumps(
                        list(applied_actions)
                        if applied_actions is not None
                        else list(prev.applied_actions if prev else [])
                    ),
                    req.isoformat() if req else None,
                    first.isoformat() if first else None,
                    last.isoformat() if last else None,
                    rows,
                    now_ist().isoformat(),
                ),
            )

    def series_info(self, key: str, timeframe: Timeframe) -> SeriesInfo | None:
        row = self.meta.conn.execute(
            "SELECT * FROM series WHERE key = ? AND timeframe = ?", (key, timeframe.value)
        ).fetchone()
        return _series_from_row(row) if row else None

    def list_series(self, *, source: str | None = None) -> list[SeriesInfo]:
        sql, args = "SELECT * FROM series", []
        if source:
            sql += " WHERE source = ?"
            args.append(source)
        rows = self.meta.conn.execute(sql + " ORDER BY key, timeframe", args).fetchall()
        return [_series_from_row(r) for r in rows]

    # ---------------------------------------------------------------- corporate actions

    def apply_corporate_actions(
        self, instrument: Instrument, timeframe: Timeframe, actions: Sequence[CorporateAction]
    ) -> list[CorporateAction]:
        """Back-adjust the stored series for actions not yet applied; return those applied."""
        info = self.series_info(instrument.key, timeframe)
        if info is None:
            return []
        todo = [
            a
            for a in actions
            if a.key == instrument.key and a.action_id not in info.applied_actions
        ]
        if not todo:
            return []
        df = self.read(instrument, timeframe)
        self.replace_series(instrument, timeframe, back_adjust(df, todo))
        self._record_series(
            instrument,
            timeframe,
            source=info.source,
            continuous=info.continuous,
            requested_from=info.requested_from,
            adjustment="back_adjusted",
            applied_actions=[*info.applied_actions, *(a.action_id for a in todo)],
        )
        return todo

    # ---------------------------------------------------------------- duckdb

    def duckdb(self) -> duckdb.DuckDBPyConnection:
        """An in-memory DuckDB connection with a ``candles`` view over every Parquet file."""
        import duckdb

        con = duckdb.connect()
        con.execute("SET TimeZone = 'Asia/Kolkata'")
        if any(self.root.rglob("*.parquet")):
            glob = str(self.root / "**" / "*.parquet").replace("'", "''")
            con.execute(
                f"CREATE VIEW candles AS SELECT * FROM read_parquet('{glob}', "
                "union_by_name = true, hive_partitioning = false)"
            )
        return con


def _empty_frame() -> pd.DataFrame:
    idx = pd.DatetimeIndex([], tz=IST_NAME, name="timestamp")
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in BAR_COLUMNS[:-1]}, index=idx)


def _read_file(path: Path, columns: list[str] | None = None) -> pd.DataFrame:
    cols = columns or ["timestamp", *BAR_COLUMNS]
    df: pd.DataFrame = pq.read_table(path, columns=cols).to_pandas()
    df = df.set_index("timestamp")
    df.index = ist_index(df.index)
    df.index.name = "timestamp"
    return df


def _series_from_row(row: Any) -> SeriesInfo:
    def ts(v: str | None) -> datetime | None:
        return datetime.fromisoformat(v) if v else None

    return SeriesInfo(
        key=row["key"],
        timeframe=Timeframe(row["timeframe"]),
        instrument=Instrument.model_validate_json(row["instrument_json"]),
        source=row["source"],
        continuous=bool(row["continuous"]),
        adjustment=row["adjustment"],
        applied_actions=tuple(json.loads(row["applied_actions"])),
        requested_from=ts(row["requested_from"]),
        first_ts=ts(row["first_ts"]),
        last_ts=ts(row["last_ts"]),
        rows=int(row["rows"]),
        updated_at=ts(row["updated_at"]),
    )


# --------------------------------------------------------------------------- corporate actions


@dataclass(frozen=True)
class CorporateAction:
    """A split or bonus. ``ratio`` is ``"A:B"``:

    * split ``A:B`` - every A shares become B (face value 10 -> 2 is ``1:5``);
    * bonus ``A:B`` - A bonus shares for every B held (``1:1`` doubles the share count).
    """

    exchange: str
    symbol: str
    ex_date: date
    action: Literal["split", "bonus"]
    ratio: str

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.symbol}"

    @property
    def action_id(self) -> str:
        return f"{self.key}:{self.ex_date.isoformat()}:{self.action}:{self.ratio}"

    @property
    def price_factor(self) -> float:
        """Multiply pre-ex-date prices by this (and divide volumes by it)."""
        a, b = (float(x) for x in self.ratio.split(":"))
        if a <= 0 or b <= 0:
            raise ValueError(f"Bad ratio {self.ratio!r}")
        return a / b if self.action == "split" else b / (a + b)


def load_corporate_actions(path: str | Path) -> list[CorporateAction]:
    """Read a CSV with columns ``exchange,symbol,ex_date,action,ratio``."""
    out: list[CorporateAction] = []
    with open(path, newline="") as fh:
        for i, row in enumerate(csv.DictReader(fh), start=2):
            action = row["action"].strip().lower()
            if action not in ("split", "bonus"):
                raise ValueError(f"{path}:{i}: action must be split or bonus, got {action!r}")
            ca = CorporateAction(
                exchange=row.get("exchange", "NSE").strip().upper() or "NSE",
                symbol=row["symbol"].strip().upper(),
                ex_date=date.fromisoformat(row["ex_date"].strip()),
                action=action,  # type: ignore[arg-type]
                ratio=row["ratio"].strip(),
            )
            _ = ca.price_factor  # validate
            out.append(ca)
    return out


def back_adjust(df: pd.DataFrame, actions: Iterable[CorporateAction]) -> pd.DataFrame:
    """Scale OHLC (and inversely volume) of bars dated before each action's ex-date."""
    out = df.copy()
    dates = pd.DatetimeIndex(out.index).date
    for ca in actions:
        mask = dates < ca.ex_date
        f = ca.price_factor
        for col in OHLC_COLUMNS:
            out.loc[mask, col] = out.loc[mask, col] * f
        out.loc[mask, "volume"] = out.loc[mask, "volume"] / f
    return out
