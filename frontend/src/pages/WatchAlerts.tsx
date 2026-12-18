import { useRef, useState } from 'react'
import { useAlertSelection, useEtfs, useSaveAlertSelection, useScanAlerts } from '../api/hooks'
import type { EtfInfo } from '../api/types'
import {
  INPUT,
  PILL_GROUP,
  TABLE,
  TABLE_WRAP,
  TD,
  TD_NUM,
  TH,
  TH_NUM,
  THEAD,
  TR,
  pill,
} from '../components/styles'
import { Card, Empty, ErrorBox, Loading, Stat, StatGrid } from '../components/ui'
import { inr, istDateTime } from '../lib/format'

/** What can be watched. A kind is added here and gets its own component below; only ETFs exist yet. */
const KINDS = [
  { id: 'etf', label: 'ETFs', ready: true },
  { id: 'stocks', label: 'Stocks', ready: false },
  { id: 'debt', label: 'Debt', ready: false },
] as const
type Kind = (typeof KINDS)[number]['id']

const NOTICE = 'rounded-lg border border-line bg-warn-soft px-3 py-2 text-sm text-ink-2'

/** One chip per ETF grouped by class; every click saves the list, and the next scan uses it. */
function EtfChips({
  etfs,
  chosen,
  onChange,
}: {
  etfs: EtfInfo[]
  chosen: Set<string>
  onChange: (next: Set<string>) => void
}) {
  const [find, setFind] = useState('')
  const q = find.trim().toUpperCase()
  const classOf = (e: EtfInfo) => e.asset_class || 'OTHER'
  const classes = [...new Set(etfs.map(classOf))].sort()
  const set = (syms: string[], to: boolean) => {
    const next = new Set(chosen)
    for (const s of syms) {
      if (to) next.add(s)
      else next.delete(s)
    }
    if (next.size > 0) onChange(next) // at least one ETF stays watched
  }
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <input
          aria-label="Find an ETF"
          placeholder="Find an ETF…"
          value={find}
          onChange={(e) => setFind(e.target.value)}
          className={`${INPUT} w-48 py-1.5`}
        />
        <span className="text-sm text-ink-3">
          {chosen.size} of {etfs.length} ETFs watched. Click an ETF to watch or stop watching it.
        </span>
      </div>
      <div className="max-h-96 space-y-3 overflow-y-auto rounded-xl border border-line p-3">
        {classes.map((c) => {
          const group = etfs.filter((e) => classOf(e) === c)
          const shown = group.filter((e) => !q || e.symbol.includes(q))
          if (shown.length === 0) return null
          const allOn = group.every((e) => chosen.has(e.symbol))
          return (
            <div key={c}>
              <div className="mb-1.5 flex items-center gap-3 text-xs text-ink-3">
                <span className="font-medium">
                  {c} ({group.filter((e) => chosen.has(e.symbol)).length}/{group.length})
                </span>
                <button
                  type="button"
                  className="text-accent hover:underline"
                  onClick={() =>
                    set(
                      group.map((e) => e.symbol),
                      !allOn,
                    )
                  }
                >
                  {allOn ? 'Stop watching all' : 'Watch all'}
                </button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {shown.map((e) => (
                  <button
                    key={e.symbol}
                    type="button"
                    title={e.name || e.symbol}
                    aria-pressed={chosen.has(e.symbol)}
                    onClick={() => set([e.symbol], !chosen.has(e.symbol))}
                    className={`rounded-full border px-2.5 py-0.5 text-xs transition-colors ${
                      chosen.has(e.symbol)
                        ? 'border-accent bg-accent text-on-accent'
                        : 'border-line bg-surface text-ink-3 line-through hover:bg-surface-2'
                    }`}
                  >
                    {e.symbol}
                  </button>
                ))}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

function EtfTrendPlanAlerts() {
  const etfs = useEtfs()
  const alerts = useAlertSelection()
  const save = useSaveAlertSelection()
  const scan = useScanAlerts()
  // What the chips show while a save is in flight; the server's list otherwise.
  const [pending, setPending] = useState<Set<string> | null>(null)
  const latest = useRef(0)

  if (etfs.error || alerts.error) return <ErrorBox error={etfs.error ?? alerts.error} />
  if (!etfs.data || !alerts.data) return <Loading />
  const a = alerts.data
  const chosen = pending ?? new Set(a.symbols)

  const change = (next: Set<string>) => {
    const id = ++latest.current
    setPending(next)
    save.mutate([...next], {
      onSettled: () => {
        if (id === latest.current) setPending(null)
      },
    })
  }
  const last = a.last_scan

  return (
    <div className="space-y-4">
      <Card title="ETF Trend Plan">
        <p className="max-w-[80ch] text-sm text-ink-2">
          The ETF Trend Plan entry rule: EMA cross-up with an RSI floor and the Nifty above its
          moving average. A signal seen during the session is provisional; the closing scan confirms
          it, and a buy would fill at the next session’s open. Read-only: no order is placed.
        </p>
        <div className="mt-4">
          <StatGrid>
            <Stat label="Alert job" value={a.enabled ? 'On' : 'Off'} />
            <Stat label="Kite session" value={a.kite_logged_in ? 'Logged in' : 'Not logged in'} />
            <Stat label="Watching" value={`${chosen.size} of ${etfs.data.length} ETFs`} />
            <Stat label="Last scan" value={last ? istDateTime(last.at) : '–'} />
          </StatGrid>
        </div>
        <div className="mt-4 space-y-2">
          {!a.enabled && (
            <p className={NOTICE}>
              The alert job is off. Set SCHEDULE__TREND_ALERTS=true in .env and restart the
              scheduler.
            </p>
          )}
          {!a.calendar_covers_year && (
            <p className={NOTICE}>
              The NSE holiday list has no entry for this year, so the scheduler would treat holidays
              as trading days. Add them to backtestlab/data/config/nse_holidays.yaml.
            </p>
          )}
          {!a.kite_logged_in && (
            <p className={NOTICE}>
              Not logged in to Kite today, so nothing is being scanned.{' '}
              <a
                href="/api/kite/login"
                target="_blank"
                rel="noreferrer"
                className="text-accent hover:underline"
              >
                Log in to Kite
              </a>{' '}
              (the Telegram message carries the same link).
            </p>
          )}
        </div>
      </Card>

      <Card title="ETFs to watch">
        <EtfChips etfs={etfs.data} chosen={chosen} onChange={change} />
        {save.isError && (
          <div className="mt-3">
            <ErrorBox error={save.error} />
          </div>
        )}
      </Card>

      <Card
        title="Latest scan"
        action={
          <button
            type="button"
            onClick={() => scan.mutate()}
            disabled={scan.isPending || !a.kite_logged_in}
            title={a.kite_logged_in ? undefined : 'Log in to Kite first'}
            className="rounded-lg border border-line-strong px-3 py-1.5 text-sm text-ink hover:bg-surface-2 disabled:opacity-50"
          >
            {scan.isPending ? 'Scanning…' : 'Scan now'}
          </button>
        }
      >
        {scan.isError && <ErrorBox error={scan.error} />}
        {!last && (
          <Empty>No scan yet. The scheduler scans on its own once you are logged in.</Empty>
        )}
        {last && (
          <div className="space-y-3">
            <p className="text-sm text-ink-3">
              {last.final ? 'Closing scan' : 'Intraday scan (provisional)'} of {last.checked} ETFs ·{' '}
              {istDateTime(last.at)} · {last.nifty_note} ·{' '}
              {last.nifty_ok ? 'Nifty filter passed' : 'Nifty filter blocked every signal'}
            </p>
            {last.triggered.length === 0 ? (
              <Empty>No ETF triggered in this scan.</Empty>
            ) : (
              <div className={TABLE_WRAP}>
                <table className={TABLE}>
                  <thead className={THEAD}>
                    <tr>
                      <th className={TH}>ETF</th>
                      <th className={TH_NUM}>Price</th>
                    </tr>
                  </thead>
                  <tbody>
                    {last.triggered.map((t) => (
                      <tr key={t.symbol} className={`${TR} bg-gain-soft/70`}>
                        <td className={TD}>{t.symbol}</td>
                        <td className={TD_NUM}>{inr(t.price)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {last.errors.length > 0 && (
              <p className="text-sm text-ink-3">
                Skipped {last.errors.length}:{' '}
                {last.errors.map((e) => `${e.symbol} (${e.error})`).join('; ')}
              </p>
            )}
          </div>
        )}
      </Card>
    </div>
  )
}

export default function WatchAlerts() {
  const [kind, setKind] = useState<Kind>('etf')
  return (
    <div className="space-y-4">
      <div className={PILL_GROUP} role="group" aria-label="What to watch">
        {KINDS.map((k) => (
          <button
            key={k.id}
            type="button"
            className={pill(kind === k.id)}
            aria-pressed={kind === k.id}
            disabled={!k.ready}
            onClick={() => setKind(k.id)}
          >
            {k.ready ? k.label : `${k.label} (soon)`}
          </button>
        ))}
      </div>
      {kind === 'etf' && <EtfTrendPlanAlerts />}
    </div>
  )
}
