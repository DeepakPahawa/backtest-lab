/** Tailwind class sets shared by every page, so tables and controls look the same everywhere. */

export const TABLE_WRAP = 'overflow-x-auto rounded-xl border border-line'
export const TABLE = 'w-full text-xs whitespace-nowrap sm:text-sm'
export const THEAD = 'sticky top-0 bg-surface-2 text-left text-xs text-ink-3'
export const TH = 'px-3 py-2 font-medium'
export const TH_NUM = `${TH} text-right`
export const TR = 'border-t border-line hover:bg-surface-2/60'
export const TD = 'px-3 py-2'
export const TD_NUM = `${TD} num text-right`

export const INPUT =
  'rounded-lg border border-line-strong bg-surface px-3 py-2 text-sm text-ink outline-none placeholder:text-ink-4 focus:border-accent'

/** Pill toggle: wrap buttons in `PILL_GROUP` (role="group"), style each with `pill(active)`. */
export const PILL_GROUP = 'inline-flex rounded-full border border-line bg-surface p-0.5'
export const pill = (active: boolean): string =>
  `rounded-full px-3.5 py-1.5 text-sm capitalize transition-colors ${
    active ? 'bg-accent text-on-accent' : 'text-ink-2 hover:bg-surface-2'
  }`

/** Status / outcome badge colours. */
export function badge(value: string | null | undefined): string {
  const v = (value ?? '').toLowerCase()
  const base = 'inline-block rounded-full px-2 py-0.5 text-xs font-medium'
  if (['done', 'success', 'completed', 'ok'].includes(v)) return `${base} bg-gain-soft text-gain`
  if (['failed', 'failure', 'error'].includes(v)) return `${base} bg-loss-soft text-loss`
  if (['running', 'queued', 'pending', 'breakeven'].includes(v))
    return `${base} bg-warn-soft text-warn`
  return `${base} bg-surface-2 text-ink-3`
}

/** Recharts colours (CSS variables, so charts follow the theme). */
export const CHART = {
  grid: 'var(--chart-grid)',
  axis: 'var(--chart-axis)',
  line: 'var(--accent)',
  loss: 'var(--loss)',
  lossSoft: 'var(--loss-soft)',
  tick: { fill: 'var(--chart-axis)', fontSize: 12 },
} as const
