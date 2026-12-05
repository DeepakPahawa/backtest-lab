# Add a data source

Kite is the live source; the platform also reads CSV / Parquet (`files`) and its own store
(`store`). A new source (another broker, a vendor API, a database) is a `DataSource` plugin.

```python
# my_vendor.py  in PLUGINS_DIR
from datetime import datetime

import pandas as pd

from backtestlab.core.enums import Exchange
from backtestlab.core.interfaces import DataSource, Params
from backtestlab.core.models import Instrument
from backtestlab.core.registry import register_data_source
from backtestlab.core.timeframe import Timeframe


class VendorParams(Params):
    api_key: str = ""


@register_data_source("my_vendor")
class VendorSource(DataSource[VendorParams]):
    """Candles from Acme Data."""

    params_model = VendorParams

    def get_instruments(self, exchange: Exchange | None = None) -> list[Instrument]: ...

    def get_history(self, instrument, timeframe: Timeframe, start: datetime, end: datetime):
        # Return a bar frame: tz-aware Asia/Kolkata DatetimeIndex = the bar's OPEN time,
        # float columns open, high, low, close, volume (oi optional), sorted, no duplicates.
        ...

    def supports(self, timeframe: Timeframe) -> bool:
        return timeframe in (Timeframe.M1, Timeframe.D1)
```

## Get its candles into the store

Everything downstream (resampling, backtests, the dashboard) reads the Parquet store, so a
source's job ends with a write:

```python
from backtestlab.data.store import ParquetStore

store.write(
    instrument,
    Timeframe.D1,
    source.get_history(instrument, Timeframe.D1, a, b),
    source="my_vendor",
    adjustment="raw",
)
```

`source` is recorded per series, and `adjustment` (`vendor`, `raw`, `back_adjusted`) says
whether prices are split/bonus adjusted. For one-off files you need no code at all:

```bash
backtestlab data import NIFTY24NOV24000CE.csv --symbol NIFTY24NOV24000CE --interval 1min \
    --exchange NFO --expiry 2024-11-28 --strike 24000 --option-type CE --underlying NIFTY
```

## Checklist

- Timestamps are the bar's **open** time in IST (naive times in the source are IST; pass
  `timezone` otherwise). Kite's 60-minute bars start at 09:15, 10:15, ... 15:15.
- Run `backtestlab data check` after the first load: it flags gaps, duplicates, bad OHLC and
  off-grid bars.
- Adjusted and unadjusted bars must not be mixed in one series. `data update` only tops up
  series whose source is `kite`, so your series is never touched by it.
- Test with `backtestlab/tests/data/fakes.py` (a fake Kite client) as the model for a fake
  vendor client; do not hit the network in tests.
