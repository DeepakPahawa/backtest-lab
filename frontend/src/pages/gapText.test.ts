import { describe, expect, it } from 'vitest'
import { gapText } from './EtfTrendPlan'

describe('gapText', () => {
  it('names the three candles and the zone for the hover', () => {
    const text = gapText({
      first_candle: '2023-03-29',
      middle_candle: '2023-03-31',
      last_candle: '2023-04-03',
      bottom: 19040,
      top: 19200,
    })
    expect(text).toContain('Candle 1')
    expect(text).toContain('Candle 2')
    expect(text).toContain('Candle 3')
    expect(text).toMatch(/19,?040/)
    expect(text).toMatch(/19,?200/)
  })
  it('is absent when a trade has no gap', () => {
    expect(gapText(null)).toBeUndefined()
    expect(gapText(undefined)).toBeUndefined()
  })
})
