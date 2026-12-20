import { describe, expect, it } from 'vitest'
import { ALL_OFF, effectiveChoice, INITIAL_CHOICE, togglesFrom } from './trendChoice'

const busy = {
  ...INITIAL_CHOICE,
  strategy_params: { min_price: 50, length: 20 },
  entry_filters: ['rsi'],
  exit_rules: ['strategy'],
  stop_mode: 'pct' as const,
  stop_value: 5,
  time_exit_bars: 10,
  use_target: false,
  exit_target_pct: 10,
}

describe('effectiveChoice', () => {
  it('sends the bare strategy while everything is off', () => {
    const e = effectiveChoice(busy, ALL_OFF)
    expect(e.entry_filters).toEqual([])
    expect(e.exit_rules).toEqual([])
    expect(e.stop_mode).toBe('default')
    expect(e.time_exit_bars).toBeNull()
    expect(e.use_target).toBe(true)
    expect(e.exit_target_pct).toBeNull()
    expect(e.strategy_params).toEqual({ length: 20 })
  })
  it('sends a block once it is switched on', () => {
    const e = effectiveChoice(busy, { filters: true, exits: true, liquidity: true, fund: false })
    expect(e).toEqual(busy)
  })
  it('restores switches from a saved request', () => {
    expect(togglesFrom(INITIAL_CHOICE, false)).toEqual(ALL_OFF)
    expect(togglesFrom(busy, true)).toEqual({
      filters: true,
      exits: true,
      liquidity: true,
      fund: true,
    })
  })
})
