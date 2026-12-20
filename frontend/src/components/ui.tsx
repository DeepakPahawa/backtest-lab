/** Shared building blocks: card, stat tile, loading and error states. */
import type { ReactNode } from 'react'

export function Card({
  title,
  action,
  children,
}: {
  title?: ReactNode
  action?: ReactNode
  children: ReactNode
}) {
  return (
    <section className="rounded-xl border border-line bg-surface p-4">
      {(title || action) && (
        <div className="mb-3 flex items-baseline justify-between gap-3">
          {title && <h2 className="text-base font-semibold text-ink">{title}</h2>}
          {action}
        </div>
      )}
      {children}
    </section>
  )
}

/** A block of settings that folds away. Closed by default so a long form stays short; `summary`
 * says what is inside or chosen without opening it. */
export function Section({
  title,
  summary,
  defaultOpen = false,
  enabled,
  onEnabledChange,
  children,
}: {
  title: ReactNode
  summary?: ReactNode
  defaultOpen?: boolean
  /** When given, the section has an on/off switch; off dims and locks its settings. */
  enabled?: boolean
  onEnabledChange?: (on: boolean) => void
  children: ReactNode
}) {
  const switchable = enabled !== undefined && onEnabledChange !== undefined
  const off = switchable && !enabled
  return (
    <details open={defaultOpen} className="group rounded-lg border border-line">
      <summary className="flex cursor-pointer list-none items-baseline gap-2 px-3 py-2 text-sm font-medium text-ink-2 select-none [&::-webkit-details-marker]:hidden">
        <span className="text-ink-3 transition-transform group-open:rotate-90" aria-hidden>
          ›
        </span>
        {title}
        {switchable && (
          <input
            type="checkbox"
            role="switch"
            checked={enabled}
            onChange={(e) => onEnabledChange(e.target.checked)}
            aria-label={`Enable ${typeof title === 'string' ? title : 'section'}`}
          />
        )}
        {(summary || off) && (
          <span className="ml-auto text-xs font-normal text-ink-3">{off ? 'off' : summary}</span>
        )}
      </summary>
      <div className={`space-y-3 border-t border-line p-3 ${off ? 'opacity-50' : ''}`} inert={off}>
        {children}
      </div>
    </details>
  )
}

export function Stat({
  label,
  value,
  className,
}: {
  label: string
  value: string
  className?: string
}) {
  return (
    <div className="rounded-xl border border-line bg-surface px-4 py-3">
      <div className="text-xs text-ink-3">{label}</div>
      <div
        className={`num mt-1 font-display text-xl font-bold tracking-[-0.01em] ${className ?? 'text-ink'}`}
      >
        {value}
      </div>
    </div>
  )
}

export function StatGrid({ children }: { children: ReactNode }) {
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-8">
      {children}
    </div>
  )
}

export function Loading() {
  return <p className="text-sm text-ink-3">Loading…</p>
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="text-sm text-ink-3">{children}</p>
}

/** Readable text for an Error, a FastAPI `{detail}` body, or anything else thrown. */
function describeError(error: unknown): string {
  if (error instanceof Error) return error.message
  if (typeof error === 'string') return error
  if (error && typeof error === 'object') {
    const detail = (error as { detail?: unknown }).detail
    if (typeof detail === 'string') return detail
    try {
      return JSON.stringify(detail ?? error)
    } catch {
      return 'Unknown error'
    }
  }
  return String(error)
}

export function ErrorBox({ error }: { error: unknown }) {
  const msg = describeError(error)
  return (
    <div
      className="rounded-xl border border-loss/40 bg-loss-soft p-4 text-sm text-ink"
      role="alert"
    >
      <strong className="text-loss">Couldn't load this.</strong> {msg}
      <div className="mt-1 text-xs text-ink-3">
        Is the API running on :8000? (<code>uv run backtestlab api serve</code>)
      </div>
    </div>
  )
}
