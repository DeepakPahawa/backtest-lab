import type { StopMode } from '../api/types'

/** The choices every trend-plan page offers: which saved strategy gives the signal, its
 * parameters, the first / last year simulated (blank = all stored data), and entry filters
 * the buy signal must also pass within `filter_within` bars (none = the strategy alone). */
export interface TrendChoice {
  strategy: string
  strategy_params: Record<string, number | string | boolean>
  start_year: number | null
  end_year: number | null
  entry_filters: string[]
  filter_within: number
  /** Level of the 'RSI above' filter, blank = null. Used only while it is ticked. */
  rsi_above: number | null
  /** Exit signals, sold when ANY fires (OR). Empty keeps the page's own exits; ['none'] = no signal. */
  exit_rules: string[]
  stop_mode: StopMode
  stop_value: number | null
  time_exit_bars: number | null
  use_target: boolean
  /** Profit target in % above the buy; null keeps the page's own target. */
  exit_target_pct: number | null
}

export const INITIAL_CHOICE: TrendChoice = {
  strategy: '',
  strategy_params: {},
  start_year: null,
  end_year: null,
  entry_filters: [],
  filter_within: 10,
  rsi_above: 50,
  exit_rules: [],
  stop_mode: 'default',
  stop_value: null,
  time_exit_bars: null,
  use_target: true,
  exit_target_pct: null,
}

/** The strategy / period / filter choices of a saved request, for restoring a page's controls. */
export function choiceFrom(req: Partial<TrendChoice>, pinned: string): TrendChoice {
  return {
    strategy: pinned,
    strategy_params: req.strategy_params ?? {},
    start_year: req.start_year ?? null,
    end_year: req.end_year ?? null,
    // runs saved with the old 'RSI between' filter load as 'RSI above' its minimum
    entry_filters: (req.entry_filters ?? []).map((n) => (n === 'rsi_range' ? 'rsi_above' : n)),
    filter_within: req.filter_within ?? INITIAL_CHOICE.filter_within,
    // a request saved before the RSI filter existed keeps the default; a saved null stays blank
    rsi_above:
      req.rsi_above ??
      (req as { rsi_min?: number | null }).rsi_min ??
      (req.rsi_above === undefined ? INITIAL_CHOICE.rsi_above : null),
    exit_rules: req.exit_rules ?? [],
    stop_mode: req.stop_mode ?? 'default',
    stop_value: req.stop_value ?? null,
    time_exit_bars: req.time_exit_bars ?? null,
    use_target: req.use_target ?? true,
    exit_target_pct: req.exit_target_pct ?? null,
  }
}

/** Strategy params that only set the liquidity floor. */
export const LIQUIDITY = ['vol_len', 'min_turnover', 'min_price']

/** Which optional blocks are switched on. Everything starts off: the bare strategy runs over the
 * period first, and a block's settings are only sent to the server once it is switched on. */
export interface Toggles {
  filters: boolean
  exits: boolean
  liquidity: boolean
  fund: boolean
}

export const ALL_OFF: Toggles = { filters: false, exits: false, liquidity: false, fund: false }

/** The choice as sent to the server: a switched-off block falls back to its neutral setting. */
export function effectiveChoice(c: TrendChoice, t: Toggles): TrendChoice {
  const params = t.liquidity
    ? c.strategy_params
    : Object.fromEntries(Object.entries(c.strategy_params).filter(([k]) => !LIQUIDITY.includes(k)))
  return {
    ...c,
    strategy_params: params,
    entry_filters: t.filters ? c.entry_filters : [],
    ...(t.exits
      ? {}
      : {
          exit_rules: [],
          stop_mode: 'default' as const,
          stop_value: null,
          time_exit_bars: null,
          use_target: true,
          exit_target_pct: null,
        }),
  }
}

/** Switches for a restored saved run: a block is on when the saved request used it. */
export function togglesFrom(req: Partial<TrendChoice>, fund: boolean): Toggles {
  return {
    filters: (req.entry_filters ?? []).length > 0,
    exits:
      (req.exit_rules ?? []).length > 0 ||
      (req.stop_mode ?? 'default') !== 'default' ||
      req.time_exit_bars != null ||
      req.use_target === false ||
      req.exit_target_pct != null,
    liquidity: Object.keys(req.strategy_params ?? {}).some((k) => LIQUIDITY.includes(k)),
    fund,
  }
}
