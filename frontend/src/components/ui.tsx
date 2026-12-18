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

export function ErrorBox({ error }: { error: unknown }) {
  const msg = error instanceof Error ? error.message : String(error)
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
