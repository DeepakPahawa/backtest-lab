"""Named symbol universes (NIFTY50, ...).

A universe is a text file of NSE symbols, one per line (``#`` comments allowed). Lookup order:
``DATA_DIR/universes/{NAME}.txt`` (written by ``backtestlab data universe sync``), then the
snapshot bundled in ``data/config/universes``. Index constituents change at every semi-annual
rebalance, so sync before relying on the bundled snapshot.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

BUNDLED_DIR = Path(__file__).parent / "config" / "universes"

NSE_INDEX_CSV: dict[str, str] = {
    "NIFTY50": "ind_nifty50list.csv",
    "NIFTYNEXT50": "ind_niftynext50list.csv",
    "NIFTY100": "ind_nifty100list.csv",
    "NIFTY200": "ind_nifty200list.csv",
    "NIFTY500": "ind_nifty500list.csv",
    "NIFTYBANK": "ind_niftybanklist.csv",
}
NSE_CSV_BASES = (
    "https://archives.nseindia.com/content/indices/",
    "https://www.niftyindices.com/IndexConstituent/",
)


class UnknownUniverseError(LookupError):
    pass


def _norm(name: str) -> str:
    return name.strip().upper().replace(" ", "").replace("_", "")


def universe_path(name: str, data_dir: Path) -> Path | None:
    key = _norm(name)
    for d in (data_dir / "universes", BUNDLED_DIR):
        p = d / f"{key}.txt"
        if p.exists():
            return p
    return None


def load_universe(name: str, data_dir: Path) -> list[str]:
    path = universe_path(name, data_dir)
    if path is None:
        known = sorted({p.stem for p in BUNDLED_DIR.glob("*.txt")} | set(NSE_INDEX_CSV))
        raise UnknownUniverseError(f"Unknown universe {name!r}. Known: {', '.join(known)}")
    symbols = []
    for line in path.read_text().splitlines():
        sym = line.split("#", 1)[0].strip().upper()
        if sym:
            symbols.append(sym)
    return symbols


def parse_constituents_csv(text: str) -> list[str]:
    reader = csv.DictReader(io.StringIO(text))
    out = []
    for row in reader:
        sym = {k.strip().lower(): v for k, v in row.items() if k}.get("symbol", "").strip()
        if sym:
            out.append(sym.upper())
    if not out:
        raise ValueError("Constituents CSV has no Symbol column / rows")
    return out


def sync_universe(name: str, data_dir: Path, *, timeout: float = 20.0) -> tuple[Path, int]:
    """Download current index constituents from NSE and save ``DATA_DIR/universes/NAME.txt``."""
    import requests

    key = _norm(name)
    if key not in NSE_INDEX_CSV:
        raise UnknownUniverseError(
            f"No NSE download for {name!r}; known: {', '.join(NSE_INDEX_CSV)}"
        )
    headers = {"User-Agent": "Mozilla/5.0 (backtestlab)", "Accept": "text/csv,*/*"}
    errors = []
    for base in NSE_CSV_BASES:
        try:
            resp = requests.get(base + NSE_INDEX_CSV[key], headers=headers, timeout=timeout)
            resp.raise_for_status()
            symbols = parse_constituents_csv(resp.text)
            break
        except Exception as exc:
            errors.append(f"{base}: {exc}")
    else:
        raise RuntimeError("Could not download constituents: " + "; ".join(errors))
    out = data_dir / "universes" / f"{key}.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# {key} constituents from NSE\n" + "\n".join(symbols) + "\n")
    return out, len(symbols)
