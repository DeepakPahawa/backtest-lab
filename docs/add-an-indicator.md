# Add an indicator

An indicator is a vectorised, causal function of a bar frame. Drop a file in
`backtestlab/indicators/` (or `PLUGINS_DIR`), and it is registered, listed, usable by strategies
and cached.

```python
# backtestlab/indicators/donchian.py
import pandas as pd
from pydantic import Field

from backtestlab.core.interfaces import Indicator, Params
from backtestlab.core.registry import register_indicator


class DonchianParams(Params):
    length: int = Field(default=20, ge=2, description="Lookback in bars")


@register_indicator("donchian")
class Donchian(Indicator[DonchianParams]):
    """Highest high / lowest low of the last `length` bars."""

    params_model = DonchianParams
    version = "1.0.0"  # bump on any output change: the cache is keyed on it

    def compute(self, bars: pd.DataFrame) -> pd.DataFrame:
        n = self.params.length
        return pd.DataFrame(
            {"upper": bars["high"].rolling(n).max(), "lower": bars["low"].rolling(n).min()},
            index=bars.index,
        )

    @property
    def warmup_bars(self) -> int:
        return self.params.length - 1
```

```bash
backtestlab indicators list
backtestlab indicators compute RELIANCE 1D donchian --length 55
```

A strategy requests it with `IndicatorRequirement("donchian", {"length": 55}, alias="dc")` and
reads `ctx.indicator("dc_upper")`.

## Rules that keep backtests honest

1. **Causal**: bar *t* may use bars `<= t` only. Never `shift(-1)`, `center=True` or whole-series
   statistics. The strategy tests catch lookahead by truncating the data, but only for the
   indicators the sample strategies use.
2. **Aligned**: return the same index as `bars`; NaN during warm-up, and say how long that is in
   `warmup_bars`.
3. **Vectorised**: no Python loop over bars (a 500-stock run calls this 500 times; see
   [performance.md](performance.md)).

## Test it

Compare against TA-Lib (a dev dependency) where an equivalent exists, as
`backtestlab/tests/indicators/test_reference.py` does; otherwise a hand-computed fixture
(`test_vwap.py`). Add the indicator to `test_indicator_values_are_stable` in
`backtestlab/tests/golden/test_golden.py` to pin its output. Reference: [indicators.md](indicators.md).
