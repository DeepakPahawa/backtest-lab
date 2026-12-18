import { useState, type ReactNode } from 'react'
import { usePlugins } from '../api/hooks'
import type { JsonSchema, PluginInfo } from '../api/types'
import { PILL_GROUP, TABLE, TD, TH, THEAD, pill } from '../components/styles'
import { Empty, ErrorBox, Loading } from '../components/ui'

const KINDS = ['strategies', 'indicators', 'patterns'] as const
type Kind = (typeof KINDS)[number]

function typeOf(s: JsonSchema): string {
  if (s.enum) return s.enum.map(String).join(' | ')
  if (s.type) return s.type
  if (s.anyOf) return s.anyOf.map(typeOf).join(' | ')
  return '–'
}

function range(s: JsonSchema): string {
  const lo = s.minimum ?? s.exclusiveMinimum
  const hi = s.maximum ?? s.exclusiveMaximum
  if (lo === undefined && hi === undefined) return '–'
  return `${lo ?? ''} … ${hi ?? ''}`
}

function ParamsTable({ schema }: { schema?: JsonSchema }) {
  const props = Object.entries(schema?.properties ?? {})
  if (props.length === 0) return <Empty>No parameters.</Empty>
  return (
    <div className="overflow-x-auto rounded-lg border border-line">
      <table className={TABLE}>
        <thead className={THEAD}>
          <tr>
            <th className={TH}>Param</th>
            <th className={TH}>Type</th>
            <th className={TH}>Default</th>
            <th className={TH}>Range</th>
            <th className={TH}>Description</th>
          </tr>
        </thead>
        <tbody>
          {props.map(([key, p]) => (
            <tr key={key} className="border-t border-line">
              <td className={`${TD} font-mono`}>{key}</td>
              <td className={TD}>{typeOf(p)}</td>
              <td className={`${TD} num`}>
                {p.default === undefined ? '–' : JSON.stringify(p.default)}
              </td>
              <td className={`${TD} num`}>{range(p)}</td>
              <td className={`${TD} whitespace-normal text-ink-2`}>{p.description ?? '–'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Chips({ items }: { items: string[] }) {
  if (items.length === 0) return <span className="text-ink-3">–</span>
  return (
    <div className="flex flex-wrap gap-1.5">
      {items.map((t) => (
        <span key={t} className="rounded-md bg-surface-2 px-2 py-0.5 font-mono text-xs text-ink-2">
          {t}
        </span>
      ))}
    </div>
  )
}

function Section({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid gap-1 sm:grid-cols-[9rem_1fr] sm:gap-3">
      <div className="text-xs font-semibold uppercase tracking-wide text-ink-3">{label}</div>
      <div className="min-w-0 text-sm text-ink-2">{children}</div>
    </div>
  )
}

/** What a strategy checks: indicators, price inputs, entry / exit rule, risk exits. */
function StrategyChecks({ p }: { p: PluginInfo }) {
  const ind = p.indicators ?? []
  const label = (i: { label: string; timeframe: string | null }) =>
    i.timeframe ? `${i.label} · ${i.timeframe}` : i.label
  return (
    <div className="mb-3 space-y-2.5 rounded-lg border border-line bg-surface-2/40 p-3">
      <Section label="Indicators">
        <Chips items={ind.filter((i) => i.role === 'signal').map(label)} />
      </Section>
      <Section label="Risk indicators">
        <Chips items={ind.filter((i) => i.role === 'risk').map(label)} />
      </Section>
      <Section label="Price inputs">
        <Chips items={[...(p.inputs ?? []), ...(p.helpers ?? []).map((h) => `${h}()`)]} />
      </Section>
      <Section label="Entry (long)">
        <code className="break-words whitespace-pre-wrap text-xs">{p.entry_long || '–'}</code>
      </Section>
      {p.entry_short && (
        <Section label="Entry (short)">
          <code className="break-words whitespace-pre-wrap text-xs">{p.entry_short}</code>
        </Section>
      )}
      {p.entry_order && (
        <Section label="Entry order">
          <code className="break-words whitespace-pre-wrap text-xs">{p.entry_order}</code>
        </Section>
      )}
      <Section label="Exit rule">
        <code className="break-words whitespace-pre-wrap text-xs">{p.exit_rule || '–'}</code>
      </Section>
      <Section label="Stops and targets">
        <Chips items={p.exits ?? []} />
      </Section>
    </div>
  )
}

function PluginCard({ p }: { p: PluginInfo }) {
  return (
    <details className="group rounded-xl border border-line bg-surface">
      <summary className="flex cursor-pointer list-none items-start gap-3 px-4 py-3 hover:bg-surface-2/60">
        <svg
          width="14"
          height="14"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          className="mt-1 shrink-0 text-ink-3 transition-transform duration-150 group-open:rotate-90"
          aria-hidden
        >
          <path d="m9 6 6 6-6 6" />
        </svg>
        <div className="min-w-0">
          <div className="text-sm font-semibold text-ink">
            {p.title || p.name}{' '}
            {p.title && <span className="font-mono text-xs font-normal text-ink-3">{p.name}</span>}{' '}
            {p.version && <span className="font-normal text-ink-4">v{p.version}</span>}
          </div>
          {p.summary && <div className="mt-0.5 text-sm text-ink-2">{p.summary}</div>}
          {(p.aliases?.length ?? 0) > 0 && (
            <div className="mt-0.5 text-xs text-ink-3">Also known as {p.aliases?.join(', ')}</div>
          )}
        </div>
      </summary>
      <div className="px-4 pb-4">
        {p.kind === 'strategies' && <StrategyChecks p={p} />}
        <ParamsTable schema={p.params_schema} />
      </div>
    </details>
  )
}

export default function Plugins() {
  const [kind, setKind] = useState<Kind>('strategies')
  const plugins = usePlugins(kind)
  const list = [...(plugins.data?.[kind] ?? [])].sort((a, b) =>
    `${a.family ?? a.name}/${a.name}`.localeCompare(`${b.family ?? b.name}/${b.name}`),
  )

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <div className={PILL_GROUP} role="group" aria-label="Plugin kind">
          {KINDS.map((k) => (
            <button
              key={k}
              type="button"
              aria-pressed={kind === k}
              className={pill(kind === k)}
              onClick={() => setKind(k)}
            >
              {k}
            </button>
          ))}
        </div>
        {plugins.data && <span className="text-ink-3">{list.length} registered</span>}
      </div>
      {plugins.isPending ? (
        <Loading />
      ) : plugins.isError ? (
        <ErrorBox error={plugins.error} />
      ) : (
        <div className="space-y-2">
          {list.map((p) => (
            <PluginCard key={p.name} p={p} />
          ))}
        </div>
      )}
    </div>
  )
}
