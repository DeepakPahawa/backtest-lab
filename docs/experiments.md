# Batch experiments & robustness

One command runs a whole matrix of **strategies x universes x timeframes x parameter grid**,
optimises each cell on an in-sample window, tests it out of sample, and ranks the result with
overfitting warnings.

```bash
backtestlab experiment run docs/examples/sectoral_sweep.yaml -j 4   # run (or resume) + leaderboard
backtestlab experiment run spec.yaml --dry-run                      # just show the matrix
backtestlab experiment plan spec.yaml --jobs                        # matrix + what is already done
backtestlab experiment leaderboard sectoral-sweep --hide OVERFIT --top 20
backtestlab experiment leaderboard sectoral-sweep --explain 5       # warnings in words
backtestlab experiment show sectoral-sweep 1                        # row 1: IS/OOS, walk-forward, MC, heatmap
backtestlab experiment heatmap sectoral-sweep 1 --html heat.html
backtestlab experiment status | list | delete ...
```

Experiment ids are `<name>-<spec hash>`; every command takes an unambiguous prefix or the name
(its latest experiment). Leaderboard row numbers work wherever a job key is wanted.

## The spec

See [examples/sectoral_sweep.yaml](examples/sectoral_sweep.yaml). Under `experiment:`

| Key | Meaning |
|---|---|
| `name`, `start`, `end`, `exchange` | Period (inclusive) and exchange. `end` is required so a spec always means the same thing. |
| `strategies` | A name, `{name, params, grid, constraints}`, or `"*"` (every registered strategy; only `grid: auto` may accompany it). `params` are fixed overrides; `grid` is `{param: [values] \| {low, high, step} \| {choices: [...]}}` or `auto` (the ranges strategies declare with `param(..., step=...)`); `constraints` such as `fast < slow` filter combos (a tiny safe expression language, never `eval`-ed; unset params use the strategy's defaults). |
| `universes` | `{index: "NIFTY IT"}`, `{industry: ...}` / `{sector: ...}` (optionally with `index`), `{symbols: [...]}`, `{symbol_list: NIFTY50}`, or generators: `{each: sectoral_indices}`, `{each: indices, of: [...]}`, `{each: industries, of: ["NIFTY 500"]}`. `exclude` and `max_symbols` trim them. Members come from the sector map as of `end`. |
| `timeframes` | Any of `1H 4H 1D 1W 1M` (also `H1 H4 D1 W1 MN1`). There is no 2H. |
| `engine` | `EngineConfig` fields: costs, slippage, sizer, intrabar rule, ... |
| `search` | `method` (grid / random / optuna), `objective`, `min_trades`, `samples` (random / optuna), `seed`, `max_combinations` (grid refuses larger grids). |
| `split` | `oos_fraction` (default 0.3) or an explicit `oos_start`. |
| `walk_forward` | `in_sample_months`, `out_of_sample_months`, `anchored`, `enabled`. |
| `monte_carlo` | `runs`, `trades` (`oos` / `is` / `all`; not `on`, which YAML reads as a boolean), `seed`, `enabled`. |
| `heatmap` | `params`: the two axes (default: the first two searched params). |
| `thresholds` | When to flag; see below. |

A job is one strategy x universe x timeframe. Strategies fixed to one timeframe (e.g.
`mtf_trend_pullback` is 4H) or using derivative execution are listed as *not applicable* for
the others, not run. Symbols without stored bars are skipped per job and recorded
(`symbols_missing`); a universe with no data at all is `NO_DATA` (retried on resume).

## What one job does

1. **Optimise in-sample.** Every param set (grid, random sample, or Optuna's TPE sampler,
   `uv sync --extra optuna`) runs on the in-sample window; the one with the best objective
   among those with at least `min_trades` trades wins (ties: more trades). If none qualifies,
   defaults are used and `no_eligible_params` is raised.
2. **Test out-of-sample.** The winner runs once on the held-out window.
3. **Walk-forward.** Rolling (or anchored) windows: optimise in-sample, then test on the next
   out-of-sample window; OOS trades are pooled. The in-sample trade floor is scaled to the
   window length (never below 5).
4. **Monte Carlo.** The order of the OOS (or IS / all) trades is shuffled `runs` times; the
   result is a max-drawdown distribution (p50 / p95 / p99 / max) and where the real order sits.
5. **Parameter stability.** The in-sample objective over two params (max over the others) as a
   heatmap, and the *neighbour ratio*: the best cell's neighbours' edge / its own edge. Near 1
   is a plateau, near 0 an isolated spike.

Look-ahead is guarded structurally: a window run gets only bars whose `bar_end` is on or before
the window's end, on every timeframe, and starts trading at the window's start (earlier bars are
indicator warm-up). Each window starts with fresh capital. `test_integrity.py` changes every
post-cut bar and checks the in-sample result does not move.

Edge = the objective measured from break-even (profit factor minus 1; the others as they are).

## Flags and verdicts

| Flag | Meaning |
|---|---|
| `low_sample_is` / `low_sample_oos` | Fewer decided trades than `min_trades` / `thresholds.min_oos_trades` (30). |
| `oos_success_drop` *(overfit)* | IS success rate - OOS success rate >= `max_success_drop_pts` (15). |
| `oos_edge_lost` *(overfit)* | Objective positive in-sample, not out-of-sample. |
| `wfa_low_efficiency` *(overfit)* | Pooled OOS edge / mean IS edge < `min_wfa_efficiency` (0.5). |
| `wfa_inconsistent` | Under `min_wfa_consistency` (0.5) of walk-forward windows profitable OOS. |
| `unstable_params` | Neighbour ratio < `min_neighbour_ratio` (0.5). |
| `mc_drawdown_risk` | Monte Carlo p95 drawdown >= `mc_dd_p95_limit_pct` (40). |
| `no_edge`, `no_eligible_params`, `no_trades` | The search found nothing to trust. |

Verdict: `NO TRADES`; `OVERFIT` (an overfit-class flag with at least `min_oos_decided` = 10 OOS
decided trades); `LOW SAMPLE` (too few OOS trades to tell, even when a flag looks bad);
`CAUTION` (other flags); `ROBUST`.

The leaderboard ranks by the **out-of-sample** objective, never the in-sample one the params were
tuned on, and shows IS and OOS side by side. `--sort`, `--hide`, `--only`, `--strategy`,
`--universe`, `--tf`, `--min-oos-trades`, `--out file.csv|xlsx`, `--json`.

## Queue: progress, resume, skipping

* **Progress**: one line per job with status, verdict, duration and an ETA (`-v` shows steps).
* **Resume**: running the same spec again continues the same experiment. Finished jobs stay;
  `PENDING`, `FAILED`, `NO_DATA` and jobs left `RUNNING` by a crash or Ctrl-C run again
  (`--no-retry` leaves failures alone). Ctrl-C saves progress and exits 130.
* **Skip by config hash**: each job's hash covers strategy code + version, params and grid,
  constraints, the universe's symbols, timeframe, period, engine, and every search / robustness
  / threshold setting. A job whose hash matches a finished job in *any* experiment is `CACHED`
  (result copied), so a renamed or extended spec only computes what is new. Changing a
  strategy's source changes its hash. `--force` recomputes everything; `--fresh` forgets this
  experiment's progress but still uses the cache. The hash does not include the stored bars:
  after `data update`, use `--force`.
* **Failures** are recorded per job (`experiment status`) and do not stop the rest.
* **Parallel**: `-j N` runs jobs in N processes (results identical to serial).

Tables `experiments` / `experiment_jobs` live in the results database (Alembic revision 0002).
Only the final per-window statistics, walk-forward windows, Monte Carlo and stability grid are
stored per job, not every trial's trades; use `backtest run --set ...` to look at one param set
in full.

## Caveats

* Optimising and then testing on a single hold-out is better than nothing but is still one draw:
  prefer jobs that hold up in walk-forward *and* have a stable neighbourhood.
* Constituents are today's (NSE publishes no history), so older periods are survivorship-biased;
  the plan prints the note.
* Success rate, expectancy and the other numbers pool all symbols of a universe (each with its
  own capital), exactly like `backtest run` on several symbols.
