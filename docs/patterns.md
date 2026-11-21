# Patterns

Chart and candlestick patterns are `PatternDetector` plugins (`backtestlab/patterns/`),
auto-discovered like indicators. They work on any timeframe (1H, 4H, 1D, 1W, 1M): they only
see an OHLCV frame indexed by bar start.

```bash
backtestlab patterns list [--kind chart|candlestick] [--params]
backtestlab patterns scan --universe NIFTY50 --tf D1 --since 2024-01-01
backtestlab patterns chart ID [--out file.html] [--no-open]
backtestlab patterns stats --by pattern,timeframe,industry
```

## The event

`PatternEvent` (in `core/interfaces.py`):

| field | meaning |
|---|---|
| `pattern` | event name, e.g. `head_and_shoulders`, `support_zone`, `hammer` |
| `timestamp` / `confirmed_at` | the bar whose **close** confirms the pattern (breakout close, or last candle) |
| `start`, `end` | first and last key point of the formation (before the breakout) |
| `direction` / `bias` | `LONG` = bullish, `SHORT` = bearish, `None` = neutral |
| `points` | labelled key points (`left_shoulder`, `head`, `peak1`, `pole_top`, ...) |
| `lines` | the pattern's lines (neckline, triangle sides, zone edges) up to the breakout |
| `level` | neckline / trendline value the breakout closed beyond |
| `target` | measured-move projection |
| `invalidation` | the price that proves the pattern wrong (the stop used for statistics) |
| `confidence` | 0-1: mean of the pattern's quality scores (match, fit, symmetry, volume...) |

## No lookahead

**Pivots.** `patterns/pivots.py` finds swing points by ZigZag (reversal of `threshold_pct` % or
`threshold_atr` ATRs) or fractals (`depth` bars each side). A pivot is only known some bars
after its extreme: each `Pivot` has `confirmed_index` / `confirmed_at`, the first bar whose
close reveals it (ZigZag: the later of the reversal bar and `index + depth`; fractal:
`index + depth`). Detectors only combine pivots that are confirmed.

**Breakouts.** A chart pattern is a *setup* once its last pivot is confirmed. From that bar on
the engine (`chart_base.py`) looks for the first close beyond the neckline / trendline:

- beyond the expected side → the pattern triggers on that bar;
- beyond the other side (e.g. a close above the head of a head & shoulders) → invalidated;
- nothing within `max_breakout_bars` (or before a triangle's apex) → dropped.

With `volume_confirm` the breakout bar's volume must be at least `volume_mult` × the mean of the
previous `volume_length` bars.

The tests check this directly: running a detector on history cut at bar *k* gives exactly the
events of the full run confirmed before *k*, for every detector on random data, and every
synthetic pattern is found when the data ends on its breakout bar but not one bar earlier.

## Chart patterns

| detector | emits | breakout |
|---|---|---|
| `double_top` / `double_bottom` | two matching peaks / troughs | close beyond the valley / peak between them |
| `triple_top` / `triple_bottom` | three matching peaks / troughs | close beyond the lower valley / higher peak |
| `head_and_shoulders` / `inverse_head_and_shoulders` | head beyond matching shoulders | close beyond the neckline (line through the two necks); stop at the right shoulder |
| `ascending_triangle`, `descending_triangle`, `symmetrical_triangle` | converging lines fitted through pivots | through the flat side / either side, before the apex |
| `rising_wedge`, `falling_wedge` | converging lines sloping the same way | against the slope |
| `rectangle`, `channel_up`, `channel_down` | parallel lines | either side |
| `bull_flag`, `bear_flag`, `bull_pennant`, `bear_pennant` | pole + small parallel / converging consolidation | first close beyond the consolidation line; target = pole height |
| `cup_and_handle` | rounded bottom between matching rims + shallow handle | close above the right rim; stop at the handle low |
| `support_resistance` | `support_zone`, `resistance_zone` | reported when a zone's `min_touches`-th pivot is confirmed |

Shared params (`ChartParams`): `pivot_method`, `pivot_depth`, `pivot_threshold_pct`,
`pivot_threshold_atr`, `tolerance_pct` / `tolerance_atr` (two prices match when within this),
`min_bars` / `max_bars` (formation length), `max_breakout_bars`, `r2_min` (trendline fit),
`volume_confirm`, `volume_mult`, `volume_length`. Trendline patterns add `converge_ratio`,
`min_inside` and `min_touches`; flags add pole and consolidation limits; the cup adds depth,
roundness (quadratic R²) and handle limits. `backtestlab patterns list --params` prints them all.

Trendlines are least-squares fits through the pivots. A line through 3+ pivots must reach
`r2_min`, or — for an almost flat line, where R² says nothing — keep its residuals within half
the tolerance. Lines through only 2 pivots are exact; raise `min_touches` to 3 to demand more.

Targets are measured moves: pattern height projected from the breakout level (triangles and
wedges use their widest height, flags the pole).

## Candlestick patterns

`doji`, `hammer`, `inverted_hammer`, `shooting_star`, `hanging_man`, `bullish_engulfing`,
`bearish_engulfing`, `bullish_harami`, `bearish_harami`, `piercing_line`, `dark_cloud_cover`,
`morning_star`, `evening_star`, `three_white_soldiers`, `three_black_crows`.

Hammer / hanging man and inverted hammer / shooting star share a shape and are told apart by
the prior trend, so they always check it. Every other pattern takes `trend_filter=true` to
require a prior downtrend (bullish) or uptrend (bearish). The trend compares the close before
the pattern with the close `trend_length` bars earlier. For statistics the invalidation is the
pattern's low / high and the target `target_r` × that risk.

## Statistics

`patterns scan` stores every event in the `pattern_events` table of the metadata database with
its symbol, timeframe, industry/sector (from the sector map), detector params and **forward
outcome** over `--horizon` bars after confirmation:

- `success` — target reached before the invalidation price
- `failure` — invalidation first (a bar touching both counts as failure)
- `expired` — neither within the horizon
- `open` — not enough bars yet; re-scanning later updates the row
- `n/a` — neutral patterns (doji)

`patterns stats --by pattern,timeframe,industry` shows counts and the success rate
`success / (success + failure + expired)`. From Python: `PatternStore(db).stats(by=...)`.

## Charts

`patterns chart ID` writes an HTML candlestick chart (plotly) of a stored pattern to
`DATA_DIR/charts/` and opens it: key points, lines, level / target / invalidation, the
confirmation bar and volume. Bars after confirmation are shown so the outcome can be judged by
eye; they were not used to detect it. From Python:

```python
from backtestlab.patterns.plot import plot_pattern, save_chart
fig = plot_pattern(bars, event, pad=30)
save_chart(fig, "chart.html")   # or fig.show()
```

## Adding a pattern

Subclass `ChartDetector` and return a `Setup` from `build` (the engine handles the breakout,
invalidation, volume and event), or subclass `PatternDetector` directly and implement `detect`.
Register it with `@register_pattern("name")` and set `patterns = ("name",)`.

```python
@register_pattern("double_top_strict")
class DoubleTopStrict(DoubleTop):
    """Double Top that needs the breakout on volume."""

    patterns = ("double_top_strict",)
    pattern_name = "double_top_strict"

    def __init__(self, params=None):
        super().__init__((params or ChartParams()).model_copy(update={"volume_confirm": True}))
```

Test it on a synthetic shape: `backtestlab/tests/patterns/synth.py` draws OHLCV bars through
waypoints, e.g. `path([(0, 100), (30, 130), (45, 115), (60, 130), (85, 100)])` is a clean
double top.
