import { useMemo, useState } from 'react'
import { useEtfScreener } from '../api/hooks'
import type { EtfScreenerRow } from '../api/types'
import {
  INPUT,
  PILL_GROUP,
  TABLE,
  TABLE_WRAP,
  TD,
  TD_NUM,
  TH,
  THEAD,
  TH_NUM,
  TR,
  pill,
} from '../components/styles'
import { Card, Empty, ErrorBox, Loading } from '../components/ui'
import { inr, int, pct, tone } from '../lib/format'

/** Filters are inputs: each one says which rows it keeps. Categories come from the API. */
const FILTERS: { label: string; keep: (r: EtfScreenerRow) => boolean }[] = [
  { label: 'All', keep: () => true },
  { label: 'My list', keep: (r) => r.in_my_list },
  { label: 'Bank', keep: (r) => r.category === 'Bank' },
  { label: 'Gold / Silver', keep: (r) => r.category === 'Gold' || r.category === 'Silver' },
  { label: 'Equity', keep: (r) => r.category === 'Equity' },
  { label: 'Debt', keep: (r) => r.category === 'Debt' },
  { label: 'Global', keep: (r) => r.category === 'Global' },
]

type SortKey = 'avg_traded_value_20d' | 'avg_volume_20d' | 'live_volume' | 'symbol'
const COLUMNS: { key: SortKey; label: string }[] = [
  { key: 'avg_traded_value_20d', label: 'Avg traded value (20d)' },
  { key: 'avg_volume_20d', label: 'Avg volume (20d)' },
  { key: 'live_volume', label: 'Live volume today' },
]

export default function EtfScreener({ onOpen }: { onOpen: (symbol: string) => void }) {
  const q = useEtfScreener()
  const [filter, setFilter] = useState(FILTERS[0].label)
  const [text, setText] = useState('')
  const [sort, setSort] = useState<SortKey>('avg_traded_value_20d')
  const [desc, setDesc] = useState(true)

  const rows = useMemo(() => {
    const keep = FILTERS.find((f) => f.label === filter)?.keep ?? (() => true)
    const t = text.trim().toLowerCase()
    const out = (q.data?.rows ?? []).filter(
      (r) => keep(r) && (!t || `${r.symbol} ${r.name}`.toLowerCase().includes(t)),
    )
    const dir = desc ? -1 : 1
    return out.sort((a, b) => {
      if (sort === 'symbol') return dir * a.symbol.localeCompare(b.symbol)
      const x = a[sort]
      const y = b[sort]
      if (x == null && y == null) return 0
      if (x == null) return 1 // missing values always last
      if (y == null) return -1
      return dir * (x - y)
    })
  }, [q.data, filter, text, sort, desc])

  const head = (key: SortKey, label: string, right = true) => (
    <th
      className={right ? TH_NUM : TH}
      aria-sort={sort === key ? (desc ? 'descending' : 'ascending') : 'none'}
    >
      <button
        type="button"
        onClick={() => {
          if (sort === key) setDesc((d) => !d)
          else {
            setSort(key)
            setDesc(key !== 'symbol')
          }
        }}
        className="hover:text-ink"
      >
        {label}
        {sort === key ? (desc ? ' ↓' : ' ↑') : ''}
      </button>
    </th>
  )

  if (q.isLoading) return <Loading />
  if (q.error != null) return <ErrorBox error={q.error} />
  if (!q.data) return <Empty>No ETFs.</Empty>

  return (
    <Card
      title="ETF liquidity screener"
      action={
        <span className="text-xs text-ink-3">
          {rows.length} of {q.data.rows.length} ETFs
          {q.data.live.available ? '' : ` · live volume unavailable: ${q.data.live.reason ?? ''}`}
        </span>
      }
    >
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <div className={PILL_GROUP} role="group" aria-label="Category">
          {FILTERS.map((f) => (
            <button
              key={f.label}
              type="button"
              onClick={() => setFilter(f.label)}
              className={pill(filter === f.label)}
            >
              {f.label}
            </button>
          ))}
        </div>
        <input
          type="search"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Filter ETFs…"
          aria-label="Filter ETFs"
          className={`${INPUT} w-48 py-1.5`}
        />
      </div>
      <div className={`${TABLE_WRAP} max-h-[70vh] overflow-y-auto`}>
        <table className={TABLE}>
          <thead className={THEAD}>
            <tr>
              {head('symbol', 'ETF', false)}
              <th className={TH}>Category</th>
              <th className={TH_NUM}>Last close</th>
              {COLUMNS.map((c) => head(c.key, c.label))}
              <th className={TH_NUM}>Premium to NAV</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr
                key={r.symbol}
                className={`${TR} cursor-pointer`}
                onClick={() => onOpen(r.symbol)}
              >
                <td className={TD}>
                  <button type="button" className="font-medium text-accent hover:underline">
                    {r.symbol}
                  </button>
                  <span className="ml-2 text-ink-3">{r.name}</span>
                </td>
                <td className={TD}>{r.category}</td>
                <td className={TD_NUM}>{inr(r.last_close)}</td>
                <td className={TD_NUM}>{inr(r.avg_traded_value_20d)}</td>
                <td className={TD_NUM}>{int(r.avg_volume_20d)}</td>
                <td className={TD_NUM}>{int(r.live_volume)}</td>
                <td className={`${TD_NUM} ${tone(r.premium_pct)}`}>{pct(r.premium_pct)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-2 text-xs text-ink-3">
        Averages use the last 20 stored daily sessions; live volume and premium come from NSE. Click
        an ETF to open its detail.
      </p>
    </Card>
  )
}
