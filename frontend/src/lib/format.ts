/**
 * Display formatting. Rules: every timestamp is shown in Asia/Kolkata whatever the browser's
 * zone (the API sends tz-aware ISO strings); money is INR with Indian digit grouping; missing
 * values render as an en dash.
 */
const IST = 'Asia/Kolkata'
const DASH = '–'

const dateFmt = new Intl.DateTimeFormat('en-IN', {
  timeZone: IST,
  year: 'numeric',
  month: 'short',
  day: '2-digit',
})
const dateTimeFmt = new Intl.DateTimeFormat('en-IN', {
  timeZone: IST,
  year: 'numeric',
  month: 'short',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})
const inrFmt = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  maximumFractionDigits: 0,
})
const intFmt = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 })
const numFmt = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 })

const missing = (v: unknown): boolean =>
  v === null || v === undefined || v === '' || (typeof v === 'number' && !Number.isFinite(v))

export function istDate(iso: string | null | undefined): string {
  return missing(iso) ? DASH : dateFmt.format(new Date(iso as string))
}

export function istDateTime(iso: string | null | undefined): string {
  return missing(iso) ? DASH : dateTimeFmt.format(new Date(iso as string))
}

export function inr(v: number | null | undefined): string {
  return missing(v) ? DASH : inrFmt.format(v as number)
}

export function num(v: number | null | undefined): string {
  return missing(v) ? DASH : numFmt.format(v as number)
}

/** A whole number (volumes, unit counts), no decimals. */
export function int(v: number | null | undefined): string {
  return missing(v) ? DASH : intFmt.format(v as number)
}

/** `v` is already a percentage (12.5 means 12.5%). */
export function pct(v: number | null | undefined): string {
  return missing(v) ? DASH : `${numFmt.format(v as number)}%`
}

/** Short run id, like git: first 8 characters (the API accepts a prefix). */
export function shortId(id: string): string {
  return id.slice(0, 8)
}

/** Text colour class for a signed number: gains green, losses red, zero / missing neutral. */
export function tone(v: number | null | undefined): string {
  if (missing(v) || v === 0) return 'text-ink'
  return (v as number) > 0 ? 'text-gain' : 'text-loss'
}
