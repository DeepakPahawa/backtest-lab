"""Historical candles from Kite Connect.

* :func:`chunk_ranges` splits a long range into requests within Kite's per-interval limit
  (kept in the ``interval_limits`` table, since Kite changes them).
* :class:`KiteFetcher` fetches one instrument, chunk by chunk, through a token-bucket rate
  limiter (~3 requests/s) with exponential-backoff retries on 429s and network errors.
* :class:`KiteDataSource` is the ``kite`` :class:`DataSource` plugin.
* :class:`BulkFetcher` runs resumable multi-instrument jobs: every chunk is written to the
  store as it arrives and the task's progress is recorded, so a rerun (``--resume JOB``)
  continues after the last completed chunk.
* :func:`plan_ranges` gives the incremental part of a request: only what is not stored yet.

Kite has no history for expired option contracts. Options are therefore captured going forward
by a daily job (``backtestlab data capture-options``); older option data can be imported from
another vendor with the ``files`` data source (``backtestlab data import``).
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from datetime import time as dtime
from typing import Any, Protocol

import pandas as pd
from pydantic import Field

from backtestlab.core.enums import Exchange, Segment
from backtestlab.core.interfaces import DataSource, Params
from backtestlab.core.market import IST, SESSION_CLOSE, SESSION_OPEN
from backtestlab.core.models import Instrument
from backtestlab.core.registry import register_data_source
from backtestlab.core.timeframe import Timeframe
from backtestlab.data.db import MetaDB
from backtestlab.data.instruments import map_kite_instrument
from backtestlab.data.kite_auth import TokenExpiredError
from backtestlab.data.ratelimit import Backoff, TokenBucket, call_with_retry
from backtestlab.data.store import SAMPLE_SOURCE, ParquetStore, normalize_bars
from backtestlab.data.timeutil import as_ist, kite_str, now_ist
from backtestlab.log import get_logger

log = get_logger(__name__)

ONE_SECOND = timedelta(seconds=1)
RETRYABLE_HTTP = frozenset({429, 500, 502, 503, 504})


class KiteHistoricalClient(Protocol):
    def historical_data(  # noqa: PLR0917 - mirrors kiteconnect's signature
        self,
        instrument_token: int,
        from_date: Any,
        to_date: Any,
        interval: str,
        continuous: bool = False,
        oi: bool = False,
    ) -> list[dict[str, Any]]: ...


class FetchError(RuntimeError):
    pass


# --------------------------------------------------------------------------- chunking


def chunk_ranges(start: datetime, end: datetime, max_days: int) -> list[tuple[datetime, datetime]]:
    """Split ``[start, end]`` into consecutive inclusive ranges spanning under ``max_days``
    days each (``to - from < max_days`` days), with no overlap and no gap."""
    if max_days <= 0:
        raise ValueError("max_days must be positive")
    start, end = as_ist(start), as_ist(end)
    out: list[tuple[datetime, datetime]] = []
    span = timedelta(days=max_days) - ONE_SECOND
    s = start
    while s <= end:
        e = min(s + span, end)
        out.append((s, e))
        s = e + ONE_SECOND
    return out


def plan_ranges(
    store: ParquetStore,
    instrument: Instrument,
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
    *,
    force: bool = False,
) -> list[tuple[datetime, datetime]]:
    """The parts of ``[start, end]`` not yet stored: before the stored (or previously
    requested) start, and after the last stored bar. If the last bar was written before it
    closed (fetched mid-session) it is fetched again so the partial bar gets replaced."""
    start, end = as_ist(start), min(as_ist(end), now_ist())
    if start > end:
        return []
    info = store.series_info(instrument.key, timeframe)
    if info is not None and info.source == SAMPLE_SOURCE:
        store.drop_series(instrument, timeframe)  # demo data never mixes with real bars
        return [(start, end)]
    if force or info is None or info.first_ts is None or info.last_ts is None:
        return [(start, end)]
    covered_from = info.first_ts
    if info.requested_from is not None:
        covered_from = min(covered_from, info.requested_from)
    out = []
    if start < covered_from:
        out.append((start, covered_from - ONE_SECOND))
    last = info.last_ts
    partial = info.updated_at is None or info.updated_at < bar_close(last, timeframe)
    if partial and end >= last:
        out.append((max(start, last), end))
    elif not partial and end >= next_bar_start(last, timeframe):
        out.append((max(start, last + ONE_SECOND), end))
    return out


def next_bar_start(ts: datetime, timeframe: Timeframe) -> datetime:
    """Earliest time a bar after the one opening at ``ts`` can open (ignoring holidays)."""
    ts = as_ist(ts)
    if not timeframe.is_intraday:
        return datetime.combine(ts.date() + timedelta(days=1), dtime(0, 0), tzinfo=IST)
    nxt = ts + timeframe.duration
    if nxt.time() >= SESSION_CLOSE or nxt.date() != ts.date():
        return datetime.combine(ts.date() + timedelta(days=1), SESSION_OPEN, tzinfo=IST)
    return nxt


def bar_close(ts: datetime, timeframe: Timeframe) -> datetime:
    """When the bar opening at ``ts`` is complete (daily bars: the 15:30 IST close)."""
    if timeframe.is_intraday:
        return as_ist(ts) + timeframe.duration
    return datetime.combine(as_ist(ts).date(), SESSION_CLOSE, tzinfo=IST)


# --------------------------------------------------------------------------- errors


def is_retryable(exc: BaseException) -> bool:
    from kiteconnect import exceptions as kex
    from requests import exceptions as rex

    if isinstance(exc, kex.TokenException | kex.InputException | kex.PermissionException):
        return False
    if isinstance(exc, kex.NetworkException):
        return True
    if isinstance(exc, kex.KiteException):
        return getattr(exc, "code", None) in RETRYABLE_HTTP
    return isinstance(exc, rex.ConnectionError | rex.Timeout)


def _translate(exc: Exception) -> Exception:
    from kiteconnect import exceptions as kex

    if isinstance(exc, kex.TokenException):
        return TokenExpiredError("Kite rejected the access token (it expires daily ~06:00 IST)")
    return exc


# --------------------------------------------------------------------------- fetcher


def candles_to_frame(records: Sequence[Mapping[str, Any]], *, keep_oi: bool) -> pd.DataFrame:
    if not records:
        return normalize_bars(
            pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
        )
    df = normalize_bars(pd.DataFrame.from_records(list(records)))
    if not keep_oi:
        df["oi"] = float("nan")
    return df


@dataclass
class KiteFetcher:
    kite: KiteHistoricalClient
    limits: Mapping[str, int]
    limiter: TokenBucket = field(default_factory=lambda: TokenBucket(3.0))
    backoff: Backoff = field(default_factory=Backoff)
    sleep: Callable[[float], None] = time.sleep

    @classmethod
    def from_db(cls, kite: KiteHistoricalClient, db: MetaDB, **kwargs: Any) -> KiteFetcher:
        return cls(kite, db.interval_limits(), **kwargs)

    def _interval(self, timeframe: Timeframe) -> str:
        interval = timeframe.kite_interval
        if interval is None:
            raise FetchError(
                f"Kite has no {timeframe.value} candles; fetch {timeframe.base.value} and resample"
            )
        return interval

    def iter_chunks(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        continuous: bool = False,
    ) -> Iterator[tuple[datetime, datetime, pd.DataFrame]]:
        """Yield ``(chunk_start, chunk_end, bars)`` for each request, oldest first."""
        interval = self._interval(timeframe)
        if continuous and (timeframe is not Timeframe.D1 or not instrument.is_derivative):
            raise FetchError("continuous=True is only supported for futures with day interval")
        try:
            max_days = self.limits[interval]
        except KeyError:
            raise FetchError(f"No request limit configured for interval {interval!r}") from None
        keep_oi = instrument.is_derivative
        for s, e in chunk_ranges(start, end, max_days):

            def request(s: datetime = s, e: datetime = e) -> list[dict[str, Any]]:
                self.limiter.acquire()
                return self.kite.historical_data(
                    instrument.instrument_token,
                    kite_str(s),
                    kite_str(e),
                    interval,
                    continuous=continuous,
                    oi=True,
                )

            try:
                records = call_with_retry(
                    request,
                    is_retryable=is_retryable,
                    backoff=self.backoff,
                    sleep=self.sleep,
                    describe=f"historical {instrument.key} {interval} {s:%Y-%m-%d}",
                )
            except Exception as exc:
                raise _translate(exc) from exc
            df = candles_to_frame(records, keep_oi=keep_oi)
            log.debug(
                "chunk_fetched",
                key=instrument.key,
                interval=interval,
                start=str(s),
                end=str(e),
                rows=len(df),
            )
            yield s, e, df

    def fetch(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        continuous: bool = False,
    ) -> pd.DataFrame:
        parts = [
            df
            for _, _, df in self.iter_chunks(
                instrument, timeframe, start, end, continuous=continuous
            )
        ]
        if not parts:
            return candles_to_frame([], keep_oi=False)
        return normalize_bars(pd.concat(parts))


# --------------------------------------------------------------------------- DataSource plugin


class KiteSourceParams(Params):
    continuous: bool = Field(default=False, description="Continuous futures data (day only)")


@register_data_source("kite")
class KiteDataSource(DataSource[KiteSourceParams]):
    """Zerodha Kite Connect historical data (needs `backtestlab kite login`)."""

    params_model = KiteSourceParams

    def __init__(
        self, params: KiteSourceParams | None = None, *, kite: Any = None, db: MetaDB | None = None
    ) -> None:
        super().__init__(params)
        self._kite = kite
        self._db = db
        self._fetcher: KiteFetcher | None = None

    def _client(self) -> Any:
        if self._kite is None:
            from backtestlab.data.kite_auth import KiteAuth
            from backtestlab.settings import get_settings

            self._kite = KiteAuth.from_settings(get_settings()).client()
        return self._kite

    def fetcher(self) -> KiteFetcher:
        if self._fetcher is None:
            from backtestlab.settings import get_settings

            settings = get_settings()
            db = self._db or MetaDB(settings.database_path)
            self._fetcher = KiteFetcher(
                self._client(),
                db.interval_limits(),
                limiter=TokenBucket(settings.kite_hist_rate),
                backoff=Backoff(retries=settings.kite_max_retries),
            )
        return self._fetcher

    def get_instruments(self, exchange: Exchange | None = None) -> list[Instrument]:
        try:
            rows = self._client().instruments(exchange.value if exchange else None)
        except Exception as exc:
            raise _translate(exc) from exc
        return [i for i in (map_kite_instrument(r) for r in rows) if i is not None]

    def get_history(
        self, instrument: Instrument, timeframe: Timeframe, start: datetime, end: datetime
    ) -> pd.DataFrame:
        df = self.fetcher().fetch(
            instrument, timeframe, start, end, continuous=self.params.continuous
        )
        return df.drop(columns="oi") if df["oi"].isna().all() else df

    def supports(self, timeframe: Timeframe) -> bool:
        return timeframe.is_native


# --------------------------------------------------------------------------- bulk jobs


def continuous_alias(contract: Instrument) -> Instrument:
    """The store identity for a continuous futures series: ``{UNDERLYING}-CONT``."""
    if contract.segment is not Segment.FUTURES or not contract.underlying:
        raise FetchError(f"{contract.key} is not a future")
    return contract.model_copy(update={"tradingsymbol": f"{contract.underlying}-CONT"})


@dataclass(frozen=True)
class FetchTask:
    instrument: Instrument
    """What to request from Kite (its token)."""
    timeframe: Timeframe
    start: datetime
    end: datetime
    continuous: bool = False
    store_as: Instrument | None = None
    """Store identity when it differs from ``instrument`` (continuous futures)."""

    @property
    def target(self) -> Instrument:
        return self.store_as or self.instrument


@dataclass
class JobResult:
    job_id: str
    done: int = 0
    failed: int = 0
    rows: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.failed == 0


ProgressFn = Callable[[int, int, FetchTask, int], None]


class BulkFetcher:
    def __init__(self, fetcher: KiteFetcher, store: ParquetStore, db: MetaDB) -> None:
        self.fetcher = fetcher
        self.store = store
        self.db = db

    def create_job(self, tasks: Sequence[FetchTask], description: str = "") -> str:
        job_id = now_ist().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        with self.db.tx() as c:
            c.execute(
                "INSERT INTO fetch_jobs (job_id, created_at, status, description) "
                "VALUES (?, ?, 'pending', ?)",
                (job_id, now_ist().isoformat(), description),
            )
            c.executemany(
                "INSERT INTO fetch_tasks (job_id, seq, instrument_json, timeframe, start, end,"
                " continuous) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        job_id,
                        i,
                        json.dumps(
                            {
                                "fetch": t.instrument.model_dump(mode="json"),
                                "store": t.target.model_dump(mode="json"),
                            }
                        ),
                        t.timeframe.value,
                        as_ist(t.start).isoformat(),
                        as_ist(t.end).isoformat(),
                        int(t.continuous),
                    )
                    for i, t in enumerate(tasks)
                ],
            )
        return job_id

    def _tasks(self, job_id: str) -> list[tuple[int, FetchTask, datetime | None, str]]:
        rows = self.db.conn.execute(
            "SELECT * FROM fetch_tasks WHERE job_id = ? ORDER BY seq", (job_id,)
        ).fetchall()
        if (
            not rows
            and self.db.conn.execute(
                "SELECT 1 FROM fetch_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            is None
        ):
            raise FetchError(f"Unknown fetch job {job_id!r}")
        out = []
        for r in rows:
            inst = json.loads(r["instrument_json"])
            task = FetchTask(
                instrument=Instrument.model_validate(inst["fetch"]),
                timeframe=Timeframe(r["timeframe"]),
                start=datetime.fromisoformat(r["start"]),
                end=datetime.fromisoformat(r["end"]),
                continuous=bool(r["continuous"]),
                store_as=Instrument.model_validate(inst["store"]),
            )
            done_until = datetime.fromisoformat(r["done_until"]) if r["done_until"] else None
            out.append((int(r["seq"]), task, done_until, r["status"]))
        return out

    def _set_task(self, job_id: str, seq: int, **fields: Any) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.db.tx() as c:
            c.execute(
                f"UPDATE fetch_tasks SET {cols} WHERE job_id = ? AND seq = ?",
                (*fields.values(), job_id, seq),
            )

    def _set_job(self, job_id: str, status: str) -> None:
        with self.db.tx() as c:
            c.execute("UPDATE fetch_jobs SET status = ? WHERE job_id = ?", (status, job_id))

    def run(self, job_id: str, progress: ProgressFn | None = None) -> JobResult:
        """Run (or resume) a job. Raises :class:`TokenExpiredError` after marking the job
        ``interrupted`` so it can be resumed after logging in again."""
        tasks = self._tasks(job_id)
        result = JobResult(job_id)
        self._set_job(job_id, "running")
        total = len(tasks)
        for n, (seq, task, done_until, status) in enumerate(tasks, start=1):
            if status == "done":
                result.done += 1
                continue
            start = done_until + ONE_SECOND if done_until else task.start
            rows = 0
            try:
                if start <= task.end:
                    for _, chunk_end, df in self.fetcher.iter_chunks(
                        task.instrument,
                        task.timeframe,
                        start,
                        task.end,
                        continuous=task.continuous,
                    ):
                        rows += self.store.write(
                            task.target,
                            task.timeframe,
                            df,
                            source="kite",
                            continuous=task.continuous,
                        )
                        self._set_task(
                            job_id, seq, done_until=chunk_end.isoformat(), status="running"
                        )
                # Remember the requested start so data before a listing date is not re-asked.
                self.store.write(
                    task.target,
                    task.timeframe,
                    candles_to_frame([], keep_oi=False),
                    source="kite",
                    continuous=task.continuous,
                    requested_from=task.start,
                )
                self._set_task(job_id, seq, status="done", error=None)
                result.done += 1
                result.rows += rows
            except TokenExpiredError:
                self._set_task(job_id, seq, status="pending")
                self._set_job(job_id, "interrupted")
                raise
            except Exception as exc:
                msg = f"{task.target.key} {task.timeframe.value}: {type(exc).__name__}: {exc}"
                log.error("fetch_task_failed", key=task.target.key, error=str(exc))
                self._set_task(job_id, seq, status="failed", error=msg[:500])
                result.failed += 1
                result.errors.append(msg)
            finally:
                if progress:
                    progress(n, total, task, rows)
        self._set_job(job_id, "done" if result.ok else "partial")
        return result

    def jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT j.job_id, j.created_at, j.status, j.description, COUNT(t.seq) AS tasks,"
            " SUM(t.status = 'done') AS done, SUM(t.status = 'failed') AS failed"
            " FROM fetch_jobs j LEFT JOIN fetch_tasks t USING (job_id)"
            " GROUP BY j.job_id ORDER BY j.created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def build_tasks(
    store: ParquetStore,
    instruments: Sequence[Instrument],
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
    *,
    force: bool = False,
    continuous: bool = False,
) -> list[FetchTask]:
    """Incremental tasks for each instrument (empty when everything is already stored)."""
    tasks = []
    for inst in instruments:
        target = continuous_alias(inst) if continuous else inst
        for s, e in plan_ranges(store, target, timeframe, start, end, force=force):
            tasks.append(FetchTask(inst, timeframe, s, e, continuous, target))
    return tasks
