import { describe, expect, it } from 'vitest'
import { inr, istDate, istDateTime, num, pct, shortId, tone } from './format'

describe('format', () => {
  it('shows times in IST regardless of the input offset', () => {
    // 03:45 UTC is 09:15 IST, the NSE open.
    expect(istDateTime('2024-03-01T03:45:00Z')).toBe('01 Mar 2024, 09:15')
    expect(istDateTime('2024-03-01T09:15:00+05:30')).toBe('01 Mar 2024, 09:15')
    // 20:00 UTC on the 1st is already the 2nd in India.
    expect(istDate('2024-03-01T20:00:00Z')).toBe('02 Mar 2024')
  })

  it('groups rupees the Indian way', () => {
    expect(inr(1234567)).toBe('₹12,34,567')
  })

  it('renders missing values as a dash', () => {
    expect(inr(null)).toBe('–')
    expect(pct(Number.NaN)).toBe('–')
    expect(istDate(undefined)).toBe('–')
  })

  it('formats numbers and ids', () => {
    expect(num(1.23456)).toBe('1.23')
    expect(pct(12.5)).toBe('12.5%')
    expect(shortId('abcdef0123456789')).toBe('abcdef01')
  })

  it('colours gains and losses', () => {
    expect(tone(12)).toBe('text-gain')
    expect(tone(-0.5)).toBe('text-loss')
    expect(tone(0)).toBe('text-ink')
    expect(tone(null)).toBe('text-ink')
  })
})
