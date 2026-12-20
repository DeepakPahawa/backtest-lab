import { Fragment, useState, type ReactNode } from 'react'
import type { SignalRow, SignalSummary, SymbolStats } from '../api/types'
import { istDate, num, pct, tone } from '../lib/format'
import { gapNote } from '../lib/gapNote'
import {
  badge,
  PILL_GROUP,
  pill,
  TABLE,
  TABLE_WRAP,
  TD,
  TD_NUM,
  TH,
  TH_NUM,
  THEAD,
  TR,
} from './styles'
import { Card, Empty, Stat, StatGrid } from './ui'

type Tab = 'overview' | 'stats'
const TABS: { id: Tab; label: string }[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'stats', label: 'Trade stats' },
]

/**
 * Result tabs of a strategy run: the fund overview and, beside it, how many trades each
 * instrument triggered and how many won or lost. Every number comes from the API (`by_symbol`).
 */
export function ResultTabs({
  overview,
  rows,
  summary,
  noun,
  exits,
}: {
  overview: ReactNode
  rows: SymbolStats[] | undefined
  summary: SignalSummary | undefined
  noun: string
  exits?: string[]
}) {
  const [tab, setTab] = useState<Tab>('overview')
  return (
    <div className="space-y-4">
      <div className={PILL_GROUP} role="tablist" aria-label="Result view">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            className={pill(tab === t.id)}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === 'overview' ? (
        overview
      ) : (
        <TradeStats rows={rows} summary={summary} noun={noun} exits={exits} />
      )}
    </div>
  )
}

type SortKey = 'win_rate_pct' | 'signals' | 'wins' | 'losses' | 'avg_win_pct' | 'avg_loss_pct'
const SORTS: { key: SortKey; label: string }[] = [
  { key: 'win_rate_pct', label: 'Win rate' },
  { key: 'signals', label: 'Signals' },
  { key: 'wins', label: 'Profitable' },
  { key: 'losses', label: 'Loss-making' },
  { key: 'avg_win_pct', label: 'Average win' },
  { key: 'avg_loss_pct', label: 'Average loss' },
]

const OUTCOME: Record<SignalRow['outcome'], { label: string; chip: string }> = {
  WIN: { label: 'Passed', chip: 'success' },
  LOSS: { label: 'Failed', chip: 'failed' },
  OPEN: { label: 'Open', chip: 'pending' },
  NO_ENTRY: { label: 'Not entered', chip: '' },
}

/** Every signal of one instrument: when it fired, how it ended under the chosen exits. */
function SignalTable({ list, colSpan }: { list: SignalRow[]; colSpan: number }) {
  return (
    <tr>
      <td colSpan={colSpan} className="bg-surface-2 px-3 py-3">
        <div className={TABLE_WRAP}>
          <table className={TABLE}>
            <thead className={THEAD}>
              <tr>
                <th className={TH}>Signal date</th>
                <th className={TH}>Result</th>
                <th className={TH}>Fair Value Gap behind it</th>
                <th className={TH_NUM}>Buy date</th>
                <th className={TH_NUM}>Buy price</th>
                <th className={TH_NUM}>Exit date</th>
                <th className={TH_NUM}>Exit price</th>
                <th className={TH_NUM}>P&amp;L %</th>
                <th className={TH_NUM}>Days</th>
                <th className={TH}>What ended it</th>
              </tr>
            </thead>
            <tbody>
              {list.map((g, i) => (
                <tr key={`${g.signal_date}:${i}`} className={TR}>
                  <td className={TD}>{istDate(g.signal_date)}</td>
                  <td className={TD}>
                    <span className={badge(OUTCOME[g.outcome].chip)}>
                      {OUTCOME[g.outcome].label}
                    </span>
                  </td>
                  <td className={`${TD} min-w-[14rem] whitespace-normal text-xs text-ink-2`}>
                    {gapNote(g.gap) ?? '–'}
                  </td>
                  <td className={TD_NUM}>{g.entry_date ? istDate(g.entry_date) : '–'}</td>
                  <td className={TD_NUM}>{num(g.entry_price)}</td>
                  <td className={TD_NUM}>{g.exit_date ? istDate(g.exit_date) : '–'}</td>
                  <td className={TD_NUM}>{num(g.exit_price)}</td>
                  <td className={`${TD_NUM} ${tone(g.pnl_pct)}`}>{pct(g.pnl_pct)}</td>
                  <td className={TD_NUM}>{num(g.days_held)}</td>
                  <td className={TD}>{g.reason || '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-ink-3">
          Passed: the signal ended above its buy price. Failed: it ended at or below it. Open: still
          held. Not entered: only when no price exists to buy at; a lapsed limit is judged as a buy
          at the next open.
        </p>
      </td>
    </tr>
  )
}

function TradeStats({
  rows,
  summary,
  noun,
  exits,
}: {
  rows: SymbolStats[] | undefined
  summary: SignalSummary | undefined
  noun: string
  exits?: string[]
}) {
  const [sort, setSort] = useState<SortKey>('win_rate_pct')
  const [open, setOpen] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  if (!rows || !summary)
    return <Empty>This run was saved before trade stats existed. Press Run again.</Empty>
  if (rows.length === 0) return <Empty>The strategy gave no signals in this period.</Empty>
  const shown = rows
    .filter((r) => r.symbol.toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => (b[sort] ?? -Infinity) - (a[sort] ?? -Infinity))
  return (
    <div className="space-y-4">
      <StatGrid>
        <Stat label={`${noun}s with signals`} value={num(rows.length)} />
        <Stat label="Signals triggered" value={num(summary.signals)} />
        <Stat label="Profitable" value={num(summary.wins)} className="text-gain" />
        <Stat label="Loss-making" value={num(summary.losses)} className="text-loss" />
        <Stat label="Win rate" value={pct(summary.win_rate_pct)} />
        <Stat label="Average win" value={pct(summary.avg_win_pct)} className="text-gain" />
        <Stat label="Average loss" value={pct(summary.avg_loss_pct)} className="text-loss" />
        <Stat label="Still open / not entered" value={`${summary.open} / ${summary.no_entry}`} />
      </StatGrid>
      {exits && exits.length > 0 && (
        <p className="text-sm text-ink-2">Exits applied: {exits.join(' · ')}</p>
      )}
      <Card title={`Signals by ${noun}`}>
        <p className="mb-3 text-sm text-ink-3">
          Every buy signal the strategy triggered, judged on its own under the chosen exits: it is
          profitable when it ends above its buy price. Win rate is profitable over profitable plus
          loss-making; open signals are not judged yet. Click a row to see each signal&apos;s date
          and result.
        </p>
        <div className="mb-3 flex flex-wrap items-center gap-3 text-sm">
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={`Find a ${noun.toLowerCase()}`}
            aria-label={`Find a ${noun.toLowerCase()}`}
            className="rounded-lg border border-line bg-surface px-3 py-1.5"
          />
          <label className="flex items-center gap-2">
            Sort by
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as SortKey)}
              className="rounded-lg border border-line bg-surface px-2 py-1.5"
            >
              {SORTS.map((o) => (
                <option key={o.key} value={o.key}>
                  {o.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className={TABLE_WRAP}>
          <table className={TABLE}>
            <thead className={THEAD}>
              <tr>
                <th className={TH}>{noun}</th>
                <th className={TH_NUM}>Signals</th>
                <th className={TH_NUM}>Profitable</th>
                <th className={TH_NUM}>Loss-making</th>
                <th className={TH_NUM}>Open</th>
                <th className={TH_NUM}>Win rate</th>
                <th className={TH_NUM}>Avg win</th>
                <th className={TH_NUM}>Avg loss</th>
                <th className={TH_NUM}>Best / worst</th>
                <th className={TH_NUM}>Avg days</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <Fragment key={r.symbol}>
                  <tr
                    className={`${TR} cursor-pointer`}
                    onClick={() => setOpen(open === r.symbol ? null : r.symbol)}
                    aria-expanded={open === r.symbol}
                  >
                    <td className={TD}>
                      <button
                        type="button"
                        className="text-left font-medium text-accent"
                        onClick={(e) => {
                          e.stopPropagation()
                          setOpen(open === r.symbol ? null : r.symbol)
                        }}
                        aria-label={`Signals of ${r.symbol}`}
                      >
                        {open === r.symbol ? '▾' : '▸'} {r.symbol}
                      </button>
                      {r.asset_class && (
                        <span className="ml-2 text-xs text-ink-3">{r.asset_class}</span>
                      )}
                    </td>
                    <SummaryCells s={r} />
                  </tr>
                  {open === r.symbol && <SignalTable list={r.signal_list} colSpan={10} />}
                </Fragment>
              ))}
            </tbody>
            <tfoot>
              <tr className="border-t-2 border-line font-medium">
                <td className={TD}>All {noun}s</td>
                <SummaryCells s={summary} />
              </tr>
            </tfoot>
          </table>
        </div>
      </Card>
    </div>
  )
}

function SummaryCells({ s }: { s: SignalSummary }) {
  return (
    <>
      <td className={TD_NUM}>{num(s.signals)}</td>
      <td className={`${TD_NUM} text-gain`}>{num(s.wins)}</td>
      <td className={`${TD_NUM} text-loss`}>{num(s.losses)}</td>
      <td className={TD_NUM}>{num(s.open)}</td>
      <td className={TD_NUM}>{pct(s.win_rate_pct)}</td>
      <td className={`${TD_NUM} ${tone(s.avg_win_pct)}`}>{pct(s.avg_win_pct)}</td>
      <td className={`${TD_NUM} ${tone(s.avg_loss_pct)}`}>{pct(s.avg_loss_pct)}</td>
      <td className={TD_NUM}>
        {pct(s.best_pct)} / {pct(s.worst_pct)}
      </td>
      <td className={TD_NUM}>{num(s.avg_days_held)}</td>
    </>
  )
}
