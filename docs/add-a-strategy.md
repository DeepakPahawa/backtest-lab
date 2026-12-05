# Add a strategy in 5 minutes

Works on a fresh checkout with no Kite login: `backtestlab sample load` writes synthetic
NIFTY 50 bars first (Docker does this for you).

**1. Scaffold** (a `.py` file, a smoke test and a run config; `--rules` makes a YAML strategy):

```bash
backtestlab sample load --no-demo          # once: demo candles
backtestlab strategy new gap_fade          # writes backtestlab/strategies/gap_fade.py + test + config
```

**2. Edit the file.** The scaffold is a working EMA-cross strategy. The parts you change:

```python
class GapFadeParams(Params):
    length: int = param(20, ge=2, le=200, step=5, description="EMA length")  # step = optimisable


@register_strategy("gap_fade")
class GapFade(Strategy[GapFadeParams]):
    """One line shown by `backtestlab strategy list`."""

    params_model = GapFadeParams
    version = "0.1.0"  # bump when behaviour changes

    def required_indicators(self):  # computed once, vectorised, cached
        return (IndicatorRequirement("ema", {"length": self.params.length}, alias="ema"),)

    def exits(self):  # stop / target / trail / time / end-of-day ...
        return (AtrStop(2.0), RiskRewardTarget(2.0), TimeExit(20))

    def on_bar(self, ctx):  # called once per closed bar; ctx has no future
        if ctx.is_flat and ctx.close > ctx.indicator("ema"):
            return [ctx.enter_long("close above EMA")]
        return []
```

**3. Run it.**

```bash
backtestlab strategy list                                   # it is already registered
backtestlab strategy run gap_fade TCS --from 2023-01-01     # quick run, no costs
backtestlab backtest run gap_fade --universe NIFTY50 --from 2023-01-01   # full engine: Zerodha charges, slippage, saved
```

**4. See it in the dashboard.** The dashboard's Backtest page lists every registered strategy and
builds its form from `params_model`, so there is nothing to wire up. Results land on the
Results and Leaderboard pages.

**5. Test and pin it.** The scaffolded `tests/strategies/test_gap_fade.py` runs it on synthetic
bars. To make sure its numbers never change silently, add its name to `STRATEGIES` in
`backtestlab/tests/golden/test_golden.py` and run `make golden-update`, then commit the new
JSON.

Outside the repo: set `PLUGINS_DIR=/path/to/dir` (or `--plugins-dir`) and
`backtestlab strategy new gap_fade --dir /path/to/dir`; no fork needed.

Other shapes: a multi-timeframe strategy overrides `primary_timeframe()` /
`required_timeframes()` (see `mtf_trend_pullback.py`); a rules-only strategy is a YAML file
(`rsi_ema_pullback.yaml`); trading futures or options instead of the stock is an
`execution` setting, not code. Full reference: [strategies.md](strategies.md).

> Sample data is synthetic: a strategy that "works" on it proves only that it runs.
