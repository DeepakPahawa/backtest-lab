/**
 * Response shapes the API returns as plain dicts (no pydantic response_model yet), so
 * schema.d.ts types them as `Record<string, unknown>`. Keep these in step with
 * services/results.py and services/plugins.py; when a route gains a response_model, delete the
 * matching type here and use the generated one.
 */

export interface Health {
  status: string
  version: string
  data_dir: string
  job_mode: string
}

export interface RunRow {
  id: string
  strategy: string
  strategy_version: string | null
  universe: { name: string | null; symbols: string[] } | null
  segment: string | null
  timeframe: string | null
  start_date: string | null
  end_date: string | null
  initial_capital: number | null
  status: string
  started_at: string | null
  finished_at: string | null
  label: string | null
  [key: string]: unknown
}

export interface RunDetail extends RunRow {
  params: Record<string, unknown> | null
  overall: Record<string, number | null>
}

export interface EquityPoint {
  time: string
  equity: number
  drawdown_pct: number
}

export interface Equity {
  run_id: string
  points: EquityPoint[]
}

export interface Trade {
  trade_id: string
  symbol: string
  side: string
  entry_time: string
  entry_price: number
  exit_time: string | null
  exit_price: number | null
  quantity: number
  net_pnl: number | null
  return_pct: number | null
  r_multiple: number | null
  exit_reason: string | null
  outcome: string | null
  [key: string]: unknown
}

export interface IndicatorUse {
  name: string
  label: string
  timeframe: string | null
  /** `signal` decides the entry or exit; `risk` only sizes the stop or target. */
  role: 'signal' | 'risk'
}

export interface PluginInfo {
  kind: string
  name: string
  summary?: string
  version?: string
  params_schema?: JsonSchema
  /** Strategies only: catalogue fields built from the rules (see services/plugins.py). */
  title?: string
  family?: string
  aliases?: string[]
  indicators?: IndicatorUse[]
  inputs?: string[]
  helpers?: string[]
  entry_long?: string
  entry_short?: string
  exit_rule?: string
  exits?: string[]
  /** How the buy is placed (market at the next open, or a limit at a price expression). */
  entry_order?: string
  [key: string]: unknown
}

export interface JsonSchema {
  type?: string
  title?: string
  description?: string
  default?: unknown
  properties?: Record<string, JsonSchema>
  required?: string[]
  enum?: unknown[]
  minimum?: number
  maximum?: number
  exclusiveMinimum?: number
  exclusiveMaximum?: number
  anyOf?: JsonSchema[]
  [key: string]: unknown
}

export type StopMode = 'default' | 'none' | 'pct' | 'trail_pct' | 'prev_low' | 'low_n'

/** GET /etf-trend-plan/options and /stock-trend-plan/options (services/trend_options.py). */
export interface TrendOptionsInfo {
  default_strategy: string
  strategies: { name: string; summary: string }[]
  /** Entry filters any strategy's buy signal can be required to pass (services/trend_filters). */
  entry_filters?: { name: string; title: string; description: string; rule: string }[]
  /** Exit signals and stop-loss kinds the user can pick (services/trend_exit_choice). */
  exit_rules?: { name: string; title: string; description: string; rule: string }[]
  stop_modes?: { name: string; title: string; unit: string }[]
  first_year: number | null
  last_year: number | null
}

/** POST /etf-trend-plan (services/etf_trend_plan.py). */
export interface TrendPlanRequest {
  capital: number
  position_pct: number
  target_pct: number
  symbols: string[] | null
  nifty_filter: boolean
  nifty_sma: number
  costs: boolean
  strategy: string
  strategy_params: Record<string, number | string | boolean>
  start_year: number | null
  end_year: number | null
  entry_filters: string[]
  filter_within: number
  rsi_above: number | null
  exit_rules: string[]
  stop_mode: StopMode
  stop_value: number | null
  time_exit_bars: number | null
  use_target: boolean
  exit_target_pct: number | null
}

export interface TrendPlanPeriod {
  period: string
  income: number
  trades: number
  wins: number
  losses: number
  equity_change: number
  start_value: number
  end_value: number
  return_pct: number
}

/** The bullish Fair Value Gap a trade retests: its three candles (daily bars, oldest first)
 * and its price zone. The zone runs from candle 1's high to candle 3's low. */
export interface FvgGap {
  first_candle: string
  middle_candle: string
  last_candle: string
  bottom: number
  top: number
}

export interface TrendPlanTrade {
  /** FVG strategies only: the gap this signal is a retest of (null when none / not an FVG run). */
  gap?: FvgGap | null
  taken: boolean
  symbol: string
  asset_class: string
  signal_date: string
  entry_date: string | null
  entry_price: number | null
  units: number | null
  invested: number | null
  pool_before: number | null
  pool_after: number | null
  target_price: number | null
  /** Stock Trend Plan: the stop set at the buy, and why the strategy sold. */
  stop_price: number | null
  exit_reason: string
  exit_date: string | null
  exit_price: number | null
  charges: number | null
  pnl: number | null
  pnl_pct: number | null
  days_held: number | null
  status: 'WIN' | 'LOSS' | 'OPEN' | 'PENDING' | 'MISSED'
  reason: string
}

/** One instrument's trade record under the strategy (`by_symbol` of a run). */
export interface SignalRow {
  signal_date: string
  outcome: 'WIN' | 'LOSS' | 'OPEN' | 'NO_ENTRY'
  entry_date: string | null
  entry_price: number | null
  exit_date: string | null
  exit_price: number | null
  pnl_pct: number | null
  days_held: number | null
  /** What ended the signal (stop, target, exit rule...), blank while open. */
  reason: string
  /** FVG strategies: the gap behind this signal (its candles and price zone). */
  gap?: FvgGap | null
}

/** What a set of signals did, judged on the signals alone (services/etf_trend_plan.py). */
export interface SignalSummary {
  signals: number
  wins: number
  losses: number
  open: number
  no_entry: number
  win_rate_pct: number | null
  avg_win_pct: number | null
  avg_loss_pct: number | null
  best_pct: number | null
  worst_pct: number | null
  avg_days_held: number | null
}

/** One instrument's signals under the strategy (`by_symbol` of a run). */
export interface SymbolStats extends SignalSummary {
  symbol: string
  asset_class: string
  signal_list: SignalRow[]
}

export interface TrendPlanResult {
  /** Absent in runs saved before trade stats existed: run again to get it. */
  by_symbol?: SymbolStats[]
  /** All instruments together (the totals row). */
  signal_summary?: SignalSummary
  /** The exit rules this run applied, in words. */
  exits?: string[]
  etfs: number
  slots: number
  excluded: number
  missing: string[]
  summary: {
    final_value: number
    profit: number
    total_return_pct: number
    cagr_pct: number | null
    max_drawdown_pct: number
    signals: number
    taken: number
    missed: number
    closed: number
    wins: number
    losses: number
    open: number
    pending: number
    win_rate_pct: number | null
    realised_income: number
    charges: number
    avg_invested_pct: number
    missed_by_reason: Record<string, number>
    first_day: string
    last_day: string
  }
  monthly: TrendPlanPeriod[]
  yearly: TrendPlanPeriod[]
  equity: { date: string; value: number }[]
  trades: TrendPlanTrade[]
}

/** POST /stock-trend-plan (services/stock_trend_plan.py). */
export interface StockTrendPlanRequest {
  capital: number
  position_pct: number
  symbols: string[] | null
  sectors: string[] | null
  min_price: number
  max_missed: number
  rank_by: 'turnover' | 'momentum'
  nifty_filter: boolean
  nifty_sma: number
  costs: boolean
  strategy: string
  strategy_params: Record<string, number | string | boolean>
  start_year: number | null
  end_year: number | null
  entry_filters: string[]
  filter_within: number
  rsi_above: number | null
  exit_rules: string[]
  stop_mode: StopMode
  stop_value: number | null
  time_exit_bars: number | null
  use_target: boolean
  exit_target_pct: number | null
}

export interface SectorRow {
  sector: string
  stocks: number
  signals: number
  taken: number
  missed: number
  closed: number
  wins: number
  income: number
  avg_pnl_pct: number | null
  signal_win_rate_pct: number | null
  median_signal_pnl_pct: number | null
  median_days_held: number | null
}

export interface StockTrendPlanResult extends Omit<TrendPlanResult, 'etfs'> {
  stocks: number
  /** The strategy's own exits (stop, trail, target, rule, time), as the API describes them. */
  exits: string[]
  has_stop: boolean
  by_sector: SectorRow[]
  /** All missed signals of the run, and how many of them the ledger lists (the newest). */
  missed_total: number
  missed_listed: number
}

export interface StockInfo {
  symbol: string
  sector: string
  industry: string | null
  indices: string[]
}

export interface EtfInfo {
  symbol: string
  asset_class: string
  /** GOLD, SILVER or empty. */
  kind: string
  name: string
  in_my_list: boolean
}

/** GET / PUT /etf-trend-plan/alerts, typed by the generated schema. */
export type AlertSelection = import('./schema').components['schemas']['AlertSelection']

export type ScanSummary = import('./schema').components['schemas']['ScanSummary']

/** The ETF Detail response, typed by the generated schema (the route has a response_model). */
export type EtfDetail = import('./schema').components['schemas']['EtfDetail']

export type EtfScreener = import('./schema').components['schemas']['Screener']
export type EtfScreenerRow = import('./schema').components['schemas']['ScreenerRow']

export type VolumeProfileResult = import('./schema').components['schemas']['VolumeProfileResult']
export type VolumePeriodProfile = import('./schema').components['schemas']['PeriodProfile']
export type VolumeSymbol = import('./schema').components['schemas']['SymbolInfo']
export type VolumeProfileQuery = NonNullable<
  import('./schema').operations['profile_volume_profile_get']['parameters']['query']
>

/** EMA Cross + Volume page (services/ema_vp_cross.py). */
export type EmaVpCrossRequest = import('./schema').components['schemas']['EmaVpCrossRequest']
export type EmaVpCrossResult = import('./schema').components['schemas']['EmaVpCrossResult']
export type EmaVpCross = import('./schema').components['schemas']['Cross']
export type EmaVpSymbol = import('./schema').components['schemas']['SymbolChoice']
