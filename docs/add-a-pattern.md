# Add a pattern

A pattern detector reads a bar frame and returns events. Each event is reported on the bar whose
**close confirms it**, so nothing in it uses later data.

## A detector (this file is tested: it registers and scans)

```python
# PLUGINS_DIR/big_gap_up.py   (or backtestlab/patterns/)
from backtestlab.core.enums import Side
from backtestlab.core.interfaces import Params, PatternDetector, PatternEvent
from backtestlab.core.registry import register_pattern


@register_pattern("big_gap_up")
class BigGapUp(PatternDetector[Params]):
    """Open more than 3% above the previous close, and the bar closes green."""

    params_model = Params
    kind = "candlestick"  # or "chart"
    patterns = ("big_gap_up",)  # the event names this detector can emit

    def detect(self, bars):
        prev_close = bars["close"].shift(1)
        hit = (bars["open"] > prev_close * 1.03) & (bars["close"] > bars["open"])
        out = []
        for ts in bars.index[hit.fillna(False)]:
            out.append(
                PatternEvent(
                    pattern="big_gap_up",
                    timestamp=ts.to_pydatetime(),  # the confirming bar: this one
                    direction=Side.LONG,  # None for neutral patterns
                    invalidation=float(bars.loc[ts, "low"]),  # the stop used for success stats
                )
            )
        return out
```

For richer events fill `points` (key prices), `level`, `target` and `start` / `end`. The
closest built-ins to copy: `patterns/candlesticks.py` for 1-3 bar patterns; for pivot-based
chart patterns subclass `ChartDetector` (`chart_base.py`, examples in `reversals.py` and
`continuations.py`) and return a `Setup`: the base class then handles the breakout,
invalidation, volume and the event.

## Use it

```bash
backtestlab patterns list
backtestlab patterns scan --universe NIFTY50 --tf 1D --since 2024-01-01   # chart patterns
backtestlab patterns scan -s TCS -t 1D -p big_gap_up -k candlestick      # yours
backtestlab patterns chart 42        # candlestick chart of pattern #42
backtestlab patterns stats --by pattern,timeframe,industry
```

Scans store each event with its forward outcome, so success rates per timeframe and industry
appear in the dashboard's Patterns page with no extra work. A strategy can trade it with
`pattern_breakout.py` as the template.

## Test it

Draw the shape with `backtestlab/tests/patterns/synth.py` (`path([(0, 100), (30, 130), ...])`),
assert the event appears on the right bar and **not** on a bar earlier, and that truncating the
data after the confirmation bar gives the same event. Add detectors to the golden test
(`test_pattern_detections_are_stable` runs every registered detector automatically).
Reference: [patterns.md](patterns.md).
