"""Sector / industry mapping and index membership history.

Kite's instrument dump has no industry or sector, so this layer keeps its own tables
(see ``db.py``):

- ``sector_map``: symbol, isin, company, industry, sector, macro_sector, source, as_of.
- ``index_snapshots`` / ``index_membership``: one row per (index, as_of) snapshot and its
  member symbols.

Sources
    * NSE index constituent CSVs (``Company Name, Industry, Symbol, Series, ISIN Code``) for
      the broad (NIFTY 50/100/200/500, ...) and sectoral (NIFTY BANK, IT, PHARMA, ...) indices.
      A snapshot of each is bundled and loaded on first use; ``backtestlab universe sync``
      downloads fresh ones. NSE's "Industry" column is its sector-level class, so NSE rows get
      ``industry == sector`` and a macro sector from ``config/nse_sectors.yaml``.
    * A manual override file (YAML or CSV), source ``manual``. Its non-empty fields overlay the
      NSE record, so it can refine just the industry of a few stocks.

History
    Every load is stamped with an ``as_of`` date and nothing is overwritten, so membership and
    classification "as of date D" use the latest snapshot on or before D. Before the first
    snapshot the earliest one is used and flagged as survivorship-biased: NSE only publishes
    current constituents, so history accumulates from the day you start syncing (or from CSVs
    you import with their historical dates).
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from backtestlab.data.db import MetaDB
from backtestlab.data.timeutil import now_ist
from backtestlab.log import get_logger

log = get_logger(__name__)

CONFIG_DIR = Path(__file__).parent / "config"
BUNDLED_INDEX_DIR = CONFIG_DIR / "indices"
TAXONOMY_FILE = CONFIG_DIR / "nse_sectors.yaml"

NSE_CSV_BASES = (
    "https://www.niftyindices.com/IndexConstituent/",
    "https://archives.nseindia.com/content/indices/",
)

SOURCE_NSE = "nse_index"
SOURCE_BUNDLED = "nse_bundled"
SOURCE_MANUAL = "manual"
MANUAL_ALWAYS = "0001-01-01"
"""``as_of`` for override rows that give no date: they apply on every date."""


class SectorMapError(ValueError):
    pass


# --------------------------------------------------------------------------- index registry


@dataclass(frozen=True)
class IndexDef:
    """An NSE index we know how to download and map to Kite / F&O names."""

    name: str
    """Canonical name, as NSE writes it (``NIFTY BANK``)."""
    csv: str
    """Constituent CSV file name on niftyindices.com."""
    kite_symbol: str
    """Tradingsymbol of the index in Kite's NSE ``INDICES`` segment."""
    fno: str | None = None
    """F&O underlying name when the index itself has derivatives (``BANKNIFTY``)."""
    aliases: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return index_key(self.name)


INDICES: tuple[IndexDef, ...] = (
    IndexDef("NIFTY 50", "ind_nifty50list.csv", "NIFTY 50", "NIFTY", ("NIFTY",)),
    IndexDef("NIFTY NEXT 50", "ind_niftynext50list.csv", "NIFTY NEXT 50", "NIFTYNXT50"),
    IndexDef("NIFTY 100", "ind_nifty100list.csv", "NIFTY 100"),
    IndexDef("NIFTY 200", "ind_nifty200list.csv", "NIFTY 200"),
    IndexDef("NIFTY 500", "ind_nifty500list.csv", "NIFTY 500"),
    IndexDef("NIFTY MIDCAP 100", "ind_niftymidcap100list.csv", "NIFTY MIDCAP 100"),
    IndexDef("NIFTY MIDCAP 150", "ind_niftymidcap150list.csv", "NIFTY MIDCAP 150"),
    IndexDef("NIFTY SMALLCAP 250", "ind_niftysmallcap250list.csv", "NIFTY SMLCAP 250"),
    IndexDef(
        "NIFTY MIDCAP SELECT",
        "ind_niftymidcapselect_list.csv",
        "NIFTY MID SELECT",
        "MIDCPNIFTY",
    ),
    IndexDef("NIFTY BANK", "ind_niftybanklist.csv", "NIFTY BANK", "BANKNIFTY"),
    IndexDef(
        "NIFTY PRIVATE BANK",
        "ind_nifty_privatebanklist.csv",
        "NIFTY PVT BANK",
        None,
        ("NIFTY PVT BANK",),
    ),
    IndexDef("NIFTY PSU BANK", "ind_niftypsubanklist.csv", "NIFTY PSU BANK"),
    IndexDef(
        "NIFTY FINANCIAL SERVICES",
        "ind_niftyfinancelist.csv",
        "NIFTY FIN SERVICE",
        "FINNIFTY",
        ("NIFTY FIN SERVICE", "NIFTY FINANCE"),
    ),
    IndexDef("NIFTY IT", "ind_niftyitlist.csv", "NIFTY IT"),
    IndexDef("NIFTY PHARMA", "ind_niftypharmalist.csv", "NIFTY PHARMA"),
    IndexDef("NIFTY HEALTHCARE", "ind_niftyhealthcarelist.csv", "NIFTY HEALTHCARE"),
    IndexDef("NIFTY AUTO", "ind_niftyautolist.csv", "NIFTY AUTO"),
    IndexDef("NIFTY FMCG", "ind_niftyfmcglist.csv", "NIFTY FMCG"),
    IndexDef("NIFTY METAL", "ind_niftymetallist.csv", "NIFTY METAL"),
    IndexDef("NIFTY REALTY", "ind_niftyrealtylist.csv", "NIFTY REALTY"),
    IndexDef("NIFTY ENERGY", "ind_niftyenergylist.csv", "NIFTY ENERGY"),
    IndexDef("NIFTY OIL & GAS", "ind_niftyoilgaslist.csv", "NIFTY OIL AND GAS"),
    IndexDef("NIFTY MEDIA", "ind_niftymedialist.csv", "NIFTY MEDIA"),
    IndexDef(
        "NIFTY CONSUMER DURABLES",
        "ind_niftyconsumerdurableslist.csv",
        "NIFTY CONSR DURBL",
        None,
        ("NIFTY CONSR DURBL",),
    ),
    IndexDef("NIFTY COMMODITIES", "ind_niftycommoditieslist.csv", "NIFTY COMMODITIES"),
)


def index_key(name: str) -> str:
    """Normalised identity of an index name: ``"Nifty Bank"`` and ``NIFTYBANK`` agree."""
    return re.sub(r"[^A-Z0-9]", "", name.upper().replace("&", "AND"))


_INDEX_LOOKUP: dict[str, IndexDef] = {}
for _d in INDICES:
    for _n in (_d.name, _d.kite_symbol, *_d.aliases, *([_d.fno] if _d.fno else [])):
        _INDEX_LOOKUP.setdefault(index_key(_n), _d)


def find_index(name: str) -> IndexDef | None:
    return _INDEX_LOOKUP.get(index_key(name))


def canonical_index_name(name: str) -> str:
    d = find_index(name)
    return d.name if d else " ".join(name.upper().split())


# --------------------------------------------------------------------------- taxonomy


def norm_label(text: str) -> str:
    """Case/punctuation-insensitive label: ``"Metals & Mining"`` == ``"metals and mining"``."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower().replace("&", " and ")).split())


class Taxonomy:
    """NSE industry -> macro-economic sector (``config/nse_sectors.yaml``)."""

    def __init__(self, macro_by_industry: Mapping[str, str]) -> None:
        self._macro = {norm_label(k): v for k, v in macro_by_industry.items()}

    @classmethod
    def load(cls, path: str | Path = TAXONOMY_FILE) -> Taxonomy:
        data = yaml.safe_load(Path(path).read_text()) or {}
        mapping: dict[str, str] = {}
        for macro, industries in (data.get("macro_sectors") or {}).items():
            for ind in industries or []:
                mapping[str(ind)] = str(macro)
        return cls(mapping)

    def macro_for(self, industry: str | None) -> str | None:
        return self._macro.get(norm_label(industry)) if industry else None


# --------------------------------------------------------------------------- parsing


@dataclass(frozen=True)
class Constituent:
    symbol: str
    isin: str | None = None
    company: str | None = None
    industry: str | None = None


def parse_index_csv(text: str) -> list[Constituent]:
    """Parse an NSE constituent CSV. Raises on anything without a ``Symbol`` column (NSE
    serves an HTML page with status 200 for unknown file names)."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    fields = {norm_label(f): f for f in reader.fieldnames or [] if f}
    if "symbol" not in fields:
        raise SectorMapError("Not an index constituents CSV: no Symbol column")

    def col(row: Mapping[str, str | None], *names: str) -> str | None:
        for n in names:
            if n in fields:
                value = (row.get(fields[n]) or "").strip()
                if value:
                    return value
        return None

    out = []
    for row in reader:
        sym = col(row, "symbol")
        if not sym:
            continue
        out.append(
            Constituent(
                symbol=sym.upper(),
                isin=col(row, "isin code", "isin"),
                company=col(row, "company name", "company"),
                industry=col(row, "industry"),
            )
        )
    if not out:
        raise SectorMapError("Constituents CSV has no rows")
    return out


@dataclass(frozen=True)
class Override:
    symbol: str
    industry: str | None = None
    sector: str | None = None
    macro_sector: str | None = None
    isin: str | None = None
    company: str | None = None
    as_of: str = MANUAL_ALWAYS


_OVERRIDE_FIELDS = ("industry", "sector", "macro_sector", "isin", "company", "as_of")


def _override(symbol: str, values: Mapping[str, Any]) -> Override:
    unknown = set(values) - set(_OVERRIDE_FIELDS) - {"symbol"}
    if unknown:
        bad = ", ".join(sorted(unknown))
        raise SectorMapError(f"Override for {symbol}: unknown field(s) {bad}")
    clean = {k: (str(v).strip() or None) if v is not None else None for k, v in values.items()}
    as_of = clean.pop("as_of", None) or MANUAL_ALWAYS
    date.fromisoformat(as_of)  # validate
    clean.pop("symbol", None)
    return Override(symbol=symbol.strip().upper(), as_of=as_of, **clean)


def parse_overrides(path: str | Path) -> list[Override]:
    """Read a manual override file.

    YAML, either a list of mappings with ``symbol`` or a mapping keyed by symbol::

        overrides:
          HDFCBANK: {industry: Private Sector Bank}
          YESBANK:  {industry: Private Sector Bank, as_of: 2020-03-06}

    or CSV with a header row: ``symbol,industry,sector,macro_sector,isin,company,as_of``.
    """
    p = Path(path)
    if p.suffix.lower() == ".csv":
        reader = csv.DictReader(io.StringIO(p.read_text().lstrip("﻿")))
        rows = [{k.strip().lower(): v for k, v in r.items() if k} for r in reader]
        return [_override(r.pop("symbol", "") or "", r) for r in rows if r.get("symbol")]
    data = yaml.safe_load(p.read_text()) or {}
    if isinstance(data, dict) and "overrides" in data:
        data = data["overrides"]
    if isinstance(data, dict):
        return [_override(str(sym), vals or {}) for sym, vals in data.items()]
    if isinstance(data, list):
        out = []
        for item in data:
            if not isinstance(item, dict) or not item.get("symbol"):
                raise SectorMapError(f"Override entries need a symbol: {item!r}")
            out.append(_override(str(item["symbol"]), item))
        return out
    raise SectorMapError(f"{p}: expected a list or mapping of overrides")


def download_index_csv(defn: IndexDef, *, timeout: float = 20.0) -> list[Constituent]:
    import requests

    headers = {"User-Agent": "Mozilla/5.0 (backtestlab)", "Accept": "text/csv,*/*"}
    errors = []
    for base in NSE_CSV_BASES:
        try:
            resp = requests.get(base + defn.csv, headers=headers, timeout=timeout)
            resp.raise_for_status()
            return parse_index_csv(resp.text)
        except Exception as exc:
            errors.append(f"{base}: {exc}")
    raise RuntimeError(f"Could not download {defn.name} constituents: " + "; ".join(errors))


# --------------------------------------------------------------------------- results


@dataclass(frozen=True)
class Classification:
    symbol: str
    industry: str | None = None
    sector: str | None = None
    macro_sector: str | None = None
    isin: str | None = None
    company: str | None = None
    sources: tuple[str, ...] = ()
    as_of: date | None = None
    """Date of the NSE record used (overrides do not change it)."""


@dataclass(frozen=True)
class Membership:
    index: str
    symbols: list[str]
    as_of: date | None
    """Snapshot used; ``None`` for a plain symbol-list universe file."""
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- the map


class SectorMap:
    def __init__(self, db: MetaDB, taxonomy: Taxonomy | None = None) -> None:
        self.db = db
        self.taxonomy = taxonomy or Taxonomy.load()

    # ---------------------------------------------------------------- loading

    def load_constituents(
        self,
        index: str,
        constituents: Sequence[Constituent],
        as_of: date,
        source: str = SOURCE_NSE,
    ) -> int:
        """Store one index snapshot plus the sector rows it carries. Re-loading the same
        (index, as_of) replaces that snapshot only."""
        name = canonical_index_name(index)
        key = index_key(name)
        day = as_of.isoformat()
        members = list({c.symbol: c for c in constituents}.values())
        with self.db.tx() as c:
            c.execute("DELETE FROM index_membership WHERE index_key = ? AND as_of = ?", (key, day))
            c.executemany(
                "INSERT INTO index_membership (index_key, as_of, symbol, isin) VALUES (?,?,?,?)",
                [(key, day, m.symbol, m.isin) for m in members],
            )
            c.execute(
                "INSERT OR REPLACE INTO index_snapshots "
                "(index_key, index_name, as_of, source, members, loaded_at) VALUES (?,?,?,?,?,?)",
                (key, name, day, source, len(members), now_ist().isoformat()),
            )
            c.executemany(
                "INSERT OR REPLACE INTO sector_map "
                "(symbol, isin, company, industry, sector, macro_sector, source, as_of) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    (
                        m.symbol,
                        m.isin,
                        m.company,
                        m.industry,
                        m.industry,
                        self.taxonomy.macro_for(m.industry),
                        source,
                        day,
                    )
                    for m in members
                    if m.industry
                ],
            )
        unmapped = sorted(
            {m.industry for m in members if m.industry and not self.taxonomy.macro_for(m.industry)}
        )
        if unmapped:
            log.warning("industry_without_macro_sector", industries=unmapped)
        log.info("index_snapshot_loaded", index=name, as_of=day, members=len(members))
        return len(members)

    def import_csv(
        self, path: str | Path, index: str, as_of: date, source: str = SOURCE_NSE
    ) -> int:
        return self.load_constituents(index, parse_index_csv(Path(path).read_text()), as_of, source)

    def sync(
        self, names: Iterable[str] | None = None, as_of: date | None = None, timeout: float = 20.0
    ) -> dict[str, int | str]:
        """Download current constituents for ``names`` (default: every known index). Returns
        members per index, or the error text for indices that failed."""
        day = as_of or now_ist().date()
        defs = INDICES if names is None else [_require_index(n) for n in names]
        out: dict[str, int | str] = {}
        for d in defs:
            try:
                out[d.name] = self.load_constituents(
                    d.name, download_index_csv(d, timeout=timeout), day
                )
            except Exception as exc:
                log.warning("index_sync_failed", index=d.name, error=str(exc))
                out[d.name] = str(exc)
        return out

    def load_bundled(self, directory: Path = BUNDLED_INDEX_DIR) -> int:
        meta = yaml.safe_load((directory / "SNAPSHOT.yaml").read_text()) or {}
        raw = meta["as_of"]
        day = raw if isinstance(raw, date) else date.fromisoformat(str(raw))
        n = 0
        for d in INDICES:
            path = directory / d.csv
            if path.exists():
                self.import_csv(path, d.name, day, SOURCE_BUNDLED)
                n += 1
        return n

    def ensure_seeded(self) -> bool:
        """Load the bundled snapshots when the database has no index snapshot at all."""
        if self.db.conn.execute("SELECT 1 FROM index_snapshots LIMIT 1").fetchone():
            return False
        self.load_bundled()
        return True

    def import_overrides(self, path: str | Path) -> int:
        rows = parse_overrides(path)
        with self.db.tx() as c:
            c.executemany(
                "INSERT OR REPLACE INTO sector_map "
                "(symbol, isin, company, industry, sector, macro_sector, source, as_of) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    (
                        o.symbol,
                        o.isin,
                        o.company,
                        o.industry,
                        o.sector,
                        o.macro_sector,
                        SOURCE_MANUAL,
                        o.as_of,
                    )
                    for o in rows
                ],
            )
        return len(rows)

    # ---------------------------------------------------------------- queries

    def snapshots(self, index: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT index_name, as_of, source, members FROM index_snapshots"
        args: list[Any] = []
        if index is not None:
            sql += " WHERE index_key = ?"
            args.append(index_key(canonical_index_name(index)))
        sql += " ORDER BY index_name, as_of"
        return [dict(r) for r in self.db.conn.execute(sql, args).fetchall()]

    def members(self, index: str, on: date | None = None) -> Membership | None:
        """Members of ``index`` on ``on`` (default: latest snapshot); ``None`` if never loaded."""
        name = canonical_index_name(index)
        key = index_key(name)
        dates = [
            date.fromisoformat(r["as_of"])
            for r in self.db.conn.execute(
                "SELECT as_of FROM index_snapshots WHERE index_key = ? ORDER BY as_of", (key,)
            ).fetchall()
        ]
        if not dates:
            return None
        notes: list[str] = []
        if on is None:
            snap = dates[-1]
        else:
            before = [d for d in dates if d <= on]
            snap = before[-1] if before else dates[0]
            if not before:
                notes.append(
                    f"{name}: no constituent snapshot on or before {on}; using {snap} "
                    "(survivorship bias: members that left the index before then are missing)"
                )
        rows = self.db.conn.execute(
            "SELECT symbol FROM index_membership WHERE index_key = ? AND as_of = ? ORDER BY symbol",
            (key, snap.isoformat()),
        ).fetchall()
        return Membership(name, [r["symbol"] for r in rows], snap, notes)

    def classify_all(self, on: date | None = None) -> dict[str, Classification]:
        """Classification of every known symbol on ``on`` (default: latest data).

        Per symbol: the latest NSE record on or before ``on`` (else the earliest one), then the
        latest manual override on or before ``on`` laid over it field by field.
        """
        rows = self.db.conn.execute("SELECT * FROM sector_map ORDER BY symbol, as_of").fetchall()
        day = on.isoformat() if on else "9999-12-31"
        by_symbol: dict[str, list[Mapping[str, Any]]] = {}
        manual: dict[str, Mapping[str, Any]] = {}
        for r in rows:
            if r["source"] == SOURCE_MANUAL:
                if r["as_of"] <= day:
                    manual[r["symbol"]] = r  # ordered by as_of: the last one wins
            else:
                by_symbol.setdefault(r["symbol"], []).append(r)
        nse: dict[str, Mapping[str, Any]] = {}
        for sym, recs in by_symbol.items():
            # a same-day download beats the bundled copy
            recs.sort(key=lambda r: (r["as_of"], r["source"] == SOURCE_NSE))
            before = [r for r in recs if r["as_of"] <= day]
            nse[sym] = before[-1] if before else recs[0]
        out: dict[str, Classification] = {}
        for sym in set(nse) | set(manual):
            base, over = nse.get(sym), manual.get(sym)
            values: dict[str, Any] = {}
            for f in ("industry", "sector", "macro_sector", "isin", "company"):
                v = over[f] if over is not None and over[f] else None
                values[f] = v if v is not None else (base[f] if base is not None else None)
            sources = ((str(base["source"]),) if base is not None else ()) + (
                (SOURCE_MANUAL,) if over is not None else ()
            )
            out[sym] = Classification(
                symbol=sym,
                sources=sources,
                as_of=date.fromisoformat(base["as_of"]) if base is not None else None,
                **values,
            )
        return out

    def classification(self, symbol: str, on: date | None = None) -> Classification | None:
        return self.classify_all(on).get(symbol.upper())

    def labels(self, level: str = "industry", on: date | None = None) -> dict[str, int]:
        """Distinct values of ``industry`` / ``sector`` / ``macro_sector`` with symbol counts."""
        if level not in ("industry", "sector", "macro_sector"):
            raise SectorMapError(f"level must be industry, sector or macro_sector, not {level!r}")
        counts: dict[str, int] = {}
        for c in self.classify_all(on).values():
            v = getattr(c, level)
            if v:
                counts[v] = counts.get(v, 0) + 1
        return dict(sorted(counts.items()))

    def symbols_matching(
        self,
        *,
        industries: Sequence[str] = (),
        sectors: Sequence[str] = (),
        macro_sectors: Sequence[str] = (),
        on: date | None = None,
    ) -> set[str]:
        """Symbols whose industry, sector or macro sector is any of the given labels.

        Raises on a label no symbol has ever had (a typo), with the closest known labels."""
        wanted = {
            "industry": {norm_label(x) for x in industries},
            "sector": {norm_label(x) for x in sectors},
            "macro_sector": {norm_label(x) for x in macro_sectors},
        }
        self._check_labels(
            wanted, {"industry": industries, "sector": sectors, "macro_sector": macro_sectors}
        )
        out = set()
        for sym, c in self.classify_all(on).items():
            for level, labels in wanted.items():
                v = getattr(c, level)
                if labels and v and norm_label(v) in labels:
                    out.add(sym)
                    break
        return out

    def _check_labels(
        self, wanted: Mapping[str, set[str]], raw: Mapping[str, Sequence[str]]
    ) -> None:
        import difflib

        for level, labels in wanted.items():
            if not labels:
                continue
            known = {
                norm_label(r[0]): r[0]
                for r in self.db.conn.execute(
                    f"SELECT DISTINCT {level} FROM sector_map WHERE {level} IS NOT NULL"
                ).fetchall()
            }
            for text in raw[level]:
                if norm_label(text) not in known:
                    close = difflib.get_close_matches(text, list(known.values()), n=3, cutoff=0.4)
                    hint = f" Did you mean: {', '.join(close)}?" if close else ""
                    raise SectorMapError(
                        f"Unknown {level.replace('_', ' ')} {text!r}.{hint} "
                        f"List them with `backtestlab universe industries --level {level}`."
                    )


def _require_index(name: str) -> IndexDef:
    d = find_index(name)
    if d is None:
        known = ", ".join(i.name for i in INDICES)
        raise SectorMapError(f"No NSE download known for {name!r}. Known: {known}")
    return d
