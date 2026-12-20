/**
 * One page per saved strategy (see pages/StrategyPage.tsx). `id` is the strategy's registry
 * name: the server runs exactly that strategy and saves the last run under it. Adding a strategy
 * page = one line here (the strategy must give a daily `entry_long` buy signal).
 */
export interface StrategyPageDef {
  id: string
  name: string
  /** Universe the page opens on until it has been run once. */
  universe: 'etf' | 'stock'
  blurb: string
}

export const STRATEGY_PAGES: StrategyPageDef[] = [
  {
    id: 'etf_income',
    name: 'ETF Income',
    universe: 'etf',
    blurb: 'EMA 9/26 cross up with RSI(14) above 50, sold at a fixed +target %.',
  },
  {
    id: 'etf_trend',
    name: 'ETF Trend',
    universe: 'etf',
    blurb: 'The same EMA 9/26 entry, held until EMA 9 crosses back below EMA 26.',
  },
  {
    id: 'stock_trend_income',
    name: 'Stock Trend Income',
    universe: 'stock',
    blurb: '55-day-high breakout on volume inside an uptrend, with ATR stop and trailing stop.',
  },
  {
    id: 'stock_trend_ema',
    name: 'Stock Trend EMA',
    universe: 'stock',
    blurb: 'EMA 9/26 cross up with close above SMA 50 and RSI above 50; ATR stop.',
  },
  {
    id: 'stock_momentum',
    name: 'Stock Momentum',
    universe: 'stock',
    blurb: 'Strong 6-month momentum near the 1-year high; sold when momentum fades.',
  },
  {
    id: 'stock_fvg_confirm',
    name: 'FVG Confirm',
    universe: 'stock',
    blurb: 'First dip into a quality bullish Fair Value Gap that closes back above its 50% line.',
  },
  {
    id: 'stock_fvg_limit',
    name: 'FVG Limit',
    universe: 'stock',
    blurb: 'A resting limit buy at the 50% line of a fresh quality bullish Fair Value Gap.',
  },
  {
    id: 'stock_fvg_retest',
    name: 'FVG Retest',
    universe: 'stock',
    blurb: 'First dip into an unfilled bullish Fair Value Gap, in an uptrend.',
  },
  {
    id: 'stock_fvg_green_retest',
    name: 'FVG Green Retest',
    universe: 'stock',
    blurb: 'FVG Retest, but only gaps whose three candles are all green.',
  },
  {
    id: 'any_rsi_divergence',
    name: 'RSI Divergence',
    universe: 'stock',
    blurb: 'A confirmed bullish RSI divergence, entered on the first close above the prior high.',
  },
  {
    id: 'supply_demand_retest',
    name: 'Supply & Demand Retest',
    universe: 'stock',
    blurb: 'First retest of a fresh demand zone that holds; sold into a supply zone.',
  },
  {
    id: 'any_instrument_trend',
    name: 'Instrument Trend',
    universe: 'etf',
    blurb: 'Close-only EMA trend with an RSI pullback recovery, for any stock or ETF.',
  },
]
