import type { FvgGap } from '../api/types'
import { istDate, num } from './format'

/** Short note of a trade's Fair Value Gap: start date and price (candle 1 high), end date and
 * price (candle 3 low). */
export function gapNote(g: FvgGap | null | undefined): string | undefined {
  if (!g) return undefined
  return (
    `FVG start ${istDate(g.first_candle)} @ ${num(g.bottom)} (high) · ` +
    `end ${istDate(g.last_candle)} @ ${num(g.top)} (low)`
  )
}
