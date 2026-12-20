import { useEffect, useMemo, useRef, useState } from 'react'
import { usePresetBridge, type PinProps } from '../lib/presetBridge'
import { gapNote } from '../lib/gapNote'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import {
  useAlertSelection,
  useEtfs,
  useSaveAlertSelection,
  useSavedRun,
  useTrendOptions,
  useTrendPlan,
} from '../api/hooks'
import type {
  EtfInfo,
  TrendPlanPeriod,
  TrendPlanRequest,
  FvgGap,
  TrendPlanResult,
  TrendPlanTrade,
} from '../api/types'
import { CHART, INPUT, PILL_GROUP, pill } from '../components/styles'
import { ResultTabs } from '../components/TradeStats'
import { TrendOptions } from '../components/TrendOptions'
import { SavedNote } from '../components/SavedNote'
import {
  ALL_OFF,
  choiceFrom,
  effectiveChoice,
  INITIAL_CHOICE,
  togglesFrom,
  type Toggles,
  type TrendChoice,
} from '../lib/trendChoice'
import { Card, Empty, ErrorBox, Section, Stat, StatGrid } from '../components/ui'
import { inr, istDate, num, pct, tone } from '../lib/format'

/** Inputs only: every result figure comes from the API. Targets are listed highest first. */
const SIZES = [100, 50, 33.33, 25, 20, 10, 5]
const TARGETS = [5, 4.5, 4, 3, 2, 1]
const SHOW = ['All', 'Taken', 'Missed', 'Open'] as const
type Show = (typeof SHOW)[number]

const ROW: Record<TrendPlanTrade['status'], string> = {
  WIN: 'bg-gain-soft/70',
  LOSS: 'bg-warn-soft/70',
  OPEN: '',
  PENDING: '',
  MISSED: 'bg-loss-soft',
}
const KEY = [
  { label: 'Target hit', swatch: 'bg-gain-soft border-gain/40' },
  { label: 'Closed at a loss', swatch: 'bg-warn-soft border-warn/40' },
  { label: 'Missed: not taken', swatch: 'bg-loss-soft border-loss/40' },
]

/** Hover text of a trade row: the Fair Value Gap candles to mark on a chart. */
export function gapText(g: FvgGap | null | undefined): string | undefined {
  if (!g) return undefined
  return [
    'Bullish Fair Value Gap this buy retests (daily candles):',
    `Candle 1: ${istDate(g.first_candle)} (its high is the gap bottom, ${num(g.bottom)})`,
    `Candle 2: ${istDate(g.middle_candle)} (the impulse)`,
    `Candle 3: ${istDate(g.last_candle)} (its low is the gap top, ${num(g.top)}); the gap exists from this close`,
    `Zone: ${num(g.bottom)} to ${num(g.top)}`,
  ].join('\n')
}

export function IncomeChart({ data, title }: { data: TrendPlanPeriod[]; title: string }) {
  return (
    <Card title={title}>
      <ResponsiveContainer width="100%" height={260}>
        <BarChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
          <CartesianGrid stroke={CHART.grid} vertical={false} />
          <XAxis dataKey="period" minTickGap={24} stroke={CHART.axis} tick={CHART.tick} />
          <YAxis
            tickFormatter={(v: number) => inr(v)}
            width={104}
            stroke={CHART.axis}
            tick={CHART.tick}
          />
          <Tooltip
            formatter={(v) => [inr(Number(v)), 'Income (closed trades)']}
            labelFormatter={(l) => String(l)}
          />
          <ReferenceLine y={0} stroke={CHART.axis} />
          <Bar dataKey="income" isAnimationActive={false}>
            {data.map((d) => (
              <Cell key={d.period} fill={d.income >= 0 ? 'var(--gain)' : CHART.loss} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
      <div className="mt-3">
        <PeriodTable rows={data} />
      </div>
    </Card>
  )
}

export function ValueChart({
  data,
  capital,
  title,
}: {
  data: TrendPlanPeriod[]
  capital: number
  title: string
}) {
  return (
    <Card title={title}>
      <ResponsiveContainer width="100%" height={240}>
        <LineChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
          <CartesianGrid stroke={CHART.grid} vertical={false} />
          <XAxis dataKey="period" minTickGap={24} stroke={CHART.axis} tick={CHART.tick} />
          <YAxis
            tickFormatter={(v: number) => inr(v)}
            width={104}
            stroke={CHART.axis}
            tick={CHART.tick}
            domain={['auto', 'auto']}
          />
          <Tooltip formatter={(v) => [inr(Number(v)), 'Fund value']} />
          <ReferenceLine y={capital} stroke={CHART.axis} strokeDasharray="4 4" />
          <Line
            type="monotone"
            dataKey="end_value"
            stroke={CHART.line}
            strokeWidth={2}
            dot={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </Card>
  )
}

/** Compact on purpose: it must fit its card without a scrollbar, so no nowrap and tight padding. */
const PT_TH = 'px-2 py-1.5 font-medium'
const PT_TD = 'px-2 py-1.5'

function PeriodTable({ rows }: { rows: TrendPlanPeriod[] }) {
  const total = rows.reduce((n, p) => n + p.income, 0)
  const trades = rows.reduce((n, p) => n + p.trades, 0)
  const wins = rows.reduce((n, p) => n + p.wins, 0)
  const result = (income: number, closed: number) =>
    income > 0 ? 'Profit' : income < 0 ? 'Loss' : closed ? 'Even' : '–'
  return (
    <div className="max-h-72 overflow-x-hidden overflow-y-auto rounded-xl border border-line">
      <table className="w-full table-fixed text-xs">
        <thead className="sticky top-0 bg-surface-2 text-left text-ink-3">
          <tr>
            <th className={`${PT_TH} w-[14%]`}>Period</th>
            <th className={`${PT_TH} w-[18%] text-right`}>Pool before</th>
            <th className={`${PT_TH} w-[18%] text-right`}>Profit / loss</th>
            <th className={`${PT_TH} w-[18%] text-right`}>Pool after</th>
            <th className={`${PT_TH} w-[10%]`}>Result</th>
            <th className={`${PT_TH} w-[8%] text-right`}>Trades</th>
            <th className={`${PT_TH} w-[8%] text-right`}>W / L</th>
            <th className={`${PT_TH} w-[10%] text-right`}>Return</th>
          </tr>
        </thead>
        <tbody className="bg-surface">
          {rows.map((p) => (
            <tr key={p.period} className="border-t border-line">
              <td className={`${PT_TD} num`}>{p.period}</td>
              <td className={`${PT_TD} num text-right`}>{inr(p.start_value)}</td>
              <td className={`${PT_TD} num text-right ${tone(p.income)}`}>{inr(p.income)}</td>
              <td className={`${PT_TD} num text-right`}>{inr(p.end_value)}</td>
              <td className={`${PT_TD} ${tone(p.income)}`}>{result(p.income, p.trades)}</td>
              <td className={`${PT_TD} num text-right`}>{p.trades}</td>
              <td className={`${PT_TD} num text-right`}>
                {p.wins}/{p.losses}
              </td>
              <td className={`${PT_TD} num text-right ${tone(p.return_pct)}`}>
                {pct(p.return_pct)}
              </td>
            </tr>
          ))}
        </tbody>
        <tfoot className="sticky bottom-0 border-t border-line-strong bg-surface-2 font-medium">
          <tr>
            <td className={PT_TD}>Total</td>
            <td className={`${PT_TD} num text-right`}>{inr(rows[0]?.start_value)}</td>
            <td className={`${PT_TD} num text-right ${tone(total)}`}>{inr(total)}</td>
            <td className={`${PT_TD} num text-right`}>{inr(rows.at(-1)?.end_value)}</td>
            <td className={`${PT_TD} ${tone(total)}`}>{result(total, trades)}</td>
            <td className={`${PT_TD} num text-right`}>{trades}</td>
            <td className={`${PT_TD} num text-right`}>
              {wins}/{trades - wins}
            </td>
            <td className={`${PT_TD} text-right`}>–</td>
          </tr>
        </tfoot>
      </table>
    </div>
  )
}

const SHOWN: Record<Show, (t: TrendPlanTrade) => boolean> = {
  All: () => true,
  Taken: (t) => t.taken && t.status !== 'PENDING',
  Missed: (t) => t.status === 'MISSED',
  Open: (t) => t.status === 'OPEN' || t.status === 'PENDING',
}

/** Rows drawn at a time: a run can list thousands of signals and the browser freezes on them all. */
const PAGE_SIZE = 100

function downloadCsv(rows: TrendPlanTrade[], file: string) {
  const url = URL.createObjectURL(new Blob([csv(rows)], { type: 'text/csv;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  a.download = file
  a.click()
  URL.revokeObjectURL(url)
}

function csv(rows: TrendPlanTrade[]): string {
  const cols = Object.keys(rows[0] ?? {}) as (keyof TrendPlanTrade)[]
  const cell = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`
  return [cols.join(','), ...rows.map((r) => cols.map((c) => cell(r[c])).join(','))].join('\n')
}

/** Ledger cells wrap and are tight so the columns fit the page without a horizontal scrollbar. */
const LH = 'px-1 py-1.5 font-medium'
const LH_NUM = `${LH} text-right`
const LD = 'px-1 py-1.5'
const LD_NUM = `${LD} num text-right`

export function Ledger({
  trades,
  noun = 'ETF',
  file = 'etf_trend_plan_trades.csv',
  showSector = false,
  hiddenMissed = 0,
}: {
  trades: TrendPlanTrade[]
  noun?: string
  file?: string
  showSector?: boolean
  /** Missed signals the API counted but did not send (only the newest are listed). */
  hiddenMissed?: number
}) {
  const [show, setShow] = useState<Show>('All')
  const [page, setPage] = useState(0)
  const rows = useMemo(() => trades.filter(SHOWN[show]), [trades, show])
  const newestFirst = useMemo(() => [...rows].reverse(), [rows])
  const pages = Math.max(1, Math.ceil(newestFirst.length / PAGE_SIZE))
  const at = Math.min(page, pages - 1)
  const shown = newestFirst.slice(at * PAGE_SIZE, (at + 1) * PAGE_SIZE)
  return (
    <Card
      title="Every signal: taken or missed"
      action={
        <button
          type="button"
          onClick={() => downloadCsv(rows, file)}
          className="text-sm text-accent hover:underline"
        >
          Download CSV
        </button>
      }
    >
      <div className="mb-3 flex flex-wrap items-center gap-4 text-sm">
        <div className={PILL_GROUP} role="group" aria-label="Show">
          {SHOW.map((s) => (
            <button
              key={s}
              type="button"
              className={pill(show === s)}
              aria-pressed={show === s}
              onClick={() => {
                setShow(s)
                setPage(0)
              }}
            >
              {s}
            </button>
          ))}
        </div>
        <span className="text-ink-3">
          {rows.length} signals, newest first
          {hiddenMissed > 0 && show !== 'Taken' && show !== 'Open'
            ? ` · ${hiddenMissed} older missed signals are counted above but not listed`
            : ''}
        </span>
        <ul className="flex flex-wrap gap-3 text-xs text-ink-3">
          {KEY.map((k) => (
            <li key={k.label} className="flex items-center gap-1.5">
              <span className={`inline-block h-3 w-3 rounded-sm border ${k.swatch}`} />
              {k.label}
            </li>
          ))}
        </ul>
      </div>
      {shown.length === 0 ? (
        <Empty>No signals match.</Empty>
      ) : (
        <div className="max-h-[640px] overflow-x-hidden overflow-y-auto rounded-xl border border-line">
          <table className="w-full text-[11px] leading-tight">
            <thead className="sticky top-0 bg-surface-2 text-left text-[11px] text-ink-3">
              <tr>
                <th className={LH}>Signal / buy date</th>
                <th className={LH}>{noun} / status</th>
                <th className={LH_NUM}>Buy ₹ / units</th>
                <th className={LH_NUM}>Pool before buy</th>
                <th className={LH_NUM}>Invested / % of pool</th>
                <th className={LH_NUM}>Target ₹ / stop ₹ / exit ₹</th>
                <th className={LH}>Exit date</th>
                <th className={LH_NUM}>P&amp;L / P&amp;L %</th>
                <th className={LH_NUM}>Pool after</th>
                <th className={LH}>Exit condition / why missed</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((t, i) => {
                const missed = t.status === 'MISSED'
                const loss = missed ? 'text-loss' : ''
                return (
                  <tr
                    key={`${t.signal_date}-${t.symbol}-${i}`}
                    className={`border-t border-line align-top ${ROW[t.status]}`}
                    title={gapText(t.gap)}
                  >
                    <td className={`${LD} num`}>
                      <div>{istDate(t.signal_date)}</div>
                      <div className="text-ink-3">{istDate(t.entry_date)}</div>
                      {t.gap && (
                        <div className="cursor-help text-accent underline decoration-dotted">
                          FVG {istDate(t.gap.first_candle)} – {istDate(t.gap.last_candle)}
                        </div>
                      )}
                    </td>
                    <td className={LD}>
                      <div className="font-medium">{t.symbol}</div>
                      {showSector && <div className="text-ink-3">{t.asset_class}</div>}
                      <div className={missed ? 'font-semibold text-loss' : 'text-ink-3'}>
                        {missed ? '✖ NOT TAKEN' : t.status}
                      </div>
                    </td>
                    <td className={LD_NUM}>
                      <div>{num(t.entry_price)}</div>
                      <div className="text-ink-3">{num(t.units)}</div>
                    </td>
                    <td className={LD_NUM}>{inr(t.pool_before)}</td>
                    <td className={LD_NUM}>
                      <div>{inr(t.invested)}</div>
                      <div className="text-ink-3">
                        {t.invested != null && t.pool_before
                          ? pct((t.invested / t.pool_before) * 100)
                          : '–'}
                      </div>
                    </td>
                    <td className={LD_NUM}>
                      <div>{num(t.target_price)}</div>
                      {t.stop_price != null && <div className="text-loss">{num(t.stop_price)}</div>}
                      <div className="text-ink-3">{num(t.exit_price)}</div>
                    </td>
                    <td className={`${LD} num`}>{istDate(t.exit_date)}</td>
                    <td className={`${LD_NUM} ${loss || tone(t.pnl)}`}>
                      <div>{inr(t.pnl)}</div>
                      <div>{pct(t.pnl_pct)}</div>
                    </td>
                    <td className={LD_NUM}>{inr(t.pool_after)}</td>
                    <td className={`${LD} ${missed ? 'text-loss' : 'text-ink-2'}`}>
                      {t.reason || (t.status === 'OPEN' ? 'Target not reached' : 'Target reached')}
                      {t.gap && (
                        <div className="mt-1 break-words whitespace-normal text-ink-3">
                          {gapNote(t.gap)}
                        </div>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {pages > 1 && (
        <div className="mt-3 flex items-center gap-3 text-sm text-ink-3">
          <button
            type="button"
            className={pill(false)}
            disabled={at === 0}
            onClick={() => setPage(at - 1)}
          >
            Newer
          </button>
          <span className="num">
            {at * PAGE_SIZE + 1}–{Math.min((at + 1) * PAGE_SIZE, newestFirst.length)} of{' '}
            {newestFirst.length}
          </span>
          <button
            type="button"
            className={pill(false)}
            disabled={at >= pages - 1}
            onClick={() => setPage(at + 1)}
          >
            Older
          </button>
        </div>
      )}
      <p className="mt-2 text-xs text-ink-3">
        Pool = fund value (cash plus holdings at their last close): before the buy. Invested is the
        whole units bought times the buy price, so it sits slightly under the share of the pool you
        chose (whole units, and a small margin kept for charges). Pool after is the value at the
        close of the day the trade was sold (open trades: the latest value). Missed rows show the
        pool when the signal was turned down, and what the trade would have done; they did not touch
        the fund.
      </p>
    </Card>
  )
}

function Results({ res, capital }: { res: TrendPlanResult; capital: number }) {
  return (
    <ResultTabs
      overview={<Overview res={res} capital={capital} />}
      rows={res.by_symbol}
      summary={res.signal_summary}
      exits={res.exits}
      noun="ETF"
    />
  )
}

function Overview({ res, capital }: { res: TrendPlanResult; capital: number }) {
  const s = res.summary
  return (
    <div className="space-y-4">
      <p className="text-sm text-ink-3">
        {res.slots} {res.slots === 1 ? 'trade' : 'trades'} open at a time · {res.etfs} ETFs traded (
        {res.excluded} excluded) · {istDate(s.first_day)} to {istDate(s.last_day)}
        {res.missing.length > 0 && ` · no stored data: ${res.missing.join(', ')}`}
      </p>
      <StatGrid>
        <Stat label="Fund value" value={inr(s.final_value)} className={tone(s.profit)} />
        <Stat label="Return" value={pct(s.total_return_pct)} className={tone(s.profit)} />
        <Stat label="CAGR" value={pct(s.cagr_pct)} className={tone(s.cagr_pct)} />
        <Stat label="Max drawdown" value={pct(s.max_drawdown_pct)} className="text-loss" />
        <Stat label="Trades taken" value={num(s.taken)} />
        <Stat label="Won / lost / open" value={`${s.wins} / ${s.losses} / ${s.open}`} />
        <Stat
          label="Signals missed"
          value={num(s.missed)}
          className={s.missed ? 'text-loss' : ''}
        />
        <Stat
          label="Income (closed)"
          value={inr(s.realised_income)}
          className={tone(s.realised_income)}
        />
      </StatGrid>
      {Object.keys(s.missed_by_reason).length > 0 && (
        <p className="text-sm text-ink-2">
          Missed because:{' '}
          {Object.entries(s.missed_by_reason)
            .map(([k, v]) => `${k} (${v})`)
            .join(' · ')}
          . Charges paid {inr(s.charges)}.
        </p>
      )}
      <div className="grid gap-4 xl:grid-cols-2">
        <IncomeChart data={res.yearly} title="Income by year" />
        <IncomeChart data={res.monthly} title="Income by month" />
        <ValueChart data={res.monthly} capital={capital} title="Fund value, month end" />
        <ValueChart data={res.yearly} capital={capital} title="Fund value, year end" />
      </div>
      <Ledger trades={res.trades} />
    </div>
  )
}

const MY_KEY = 'btl-trend-my-list'
const MY_GROUP = 'MY LIST'

function readMine(): Set<string> | null {
  try {
    const raw = localStorage.getItem(MY_KEY)
    return raw ? new Set(JSON.parse(raw) as string[]) : null
  } catch {
    return null
  }
}

/** Presets, "My list" and one clickable chip per ETF grouped by class; click a chip to add or remove it. */
function EtfPicker({
  etfs,
  error,
  picked,
  onChange,
}: {
  etfs: EtfInfo[] | undefined
  error: unknown
  picked: Set<string> | null
  onChange: (next: Set<string> | null) => void
}) {
  const [find, setFind] = useState('')
  const [editing, setEditing] = useState(false)
  const [saved, setSaved] = useState<Set<string> | null>(readMine)
  if (error) return <ErrorBox error={error} />
  if (!etfs) return <p className="mt-4 text-sm text-ink-3">Loading ETFs…</p>

  // My list: what you saved, else the list the API ships.
  const mine = saved ?? new Set(etfs.filter((e) => e.in_my_list).map((e) => e.symbol))
  const saveMine = (next: Set<string> | null) => {
    setSaved(next)
    try {
      if (next) localStorage.setItem(MY_KEY, JSON.stringify([...next]))
      else localStorage.removeItem(MY_KEY)
    } catch {
      /* not persisted */
    }
  }
  const presets: { label: string; keep: (e: EtfInfo) => boolean }[] = [
    { label: 'My list', keep: (e) => mine.has(e.symbol) },
    { label: 'Include all ETFs', keep: () => true },
    { label: 'Exclude gold and silver ETFs', keep: (e) => e.kind === '' },
    { label: 'Exclude commodity ETFs', keep: (e) => e.asset_class !== 'COMMODITY' },
  ]

  const selectedNow = (s: string) => (picked ? picked.has(s) : true)
  const on = (s: string) => (editing ? mine.has(s) : selectedNow(s))
  const count = etfs.filter((e) => selectedNow(e.symbol)).length
  const toggle = (syms: string[], to: boolean) => {
    const base = editing
      ? mine
      : new Set(etfs.filter((e) => selectedNow(e.symbol)).map((e) => e.symbol))
    const next = new Set(base)
    for (const s of syms) {
      if (to) next.add(s)
      else next.delete(s)
    }
    if (editing) saveMine(next)
    else onChange(next)
  }

  const classOf = (e: EtfInfo) => e.asset_class || 'OTHER'
  const groups: [string, EtfInfo[]][] = [
    ...(editing ? [] : [[MY_GROUP, etfs.filter((e) => mine.has(e.symbol))] as [string, EtfInfo[]]]),
    ...[...new Set(etfs.map(classOf))]
      .sort()
      .map((c) => [c, etfs.filter((e) => classOf(e) === c)] as [string, EtfInfo[]]),
  ]
  const q = find.trim().toUpperCase()
  return (
    <div className="mt-4 space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <div className={PILL_GROUP} role="group" aria-label="ETF presets">
          {presets.map((p) => {
            const syms = etfs.filter(p.keep).map((e) => e.symbol)
            const active = !editing && syms.length === count && syms.every(selectedNow)
            return (
              <button
                key={p.label}
                type="button"
                className={pill(active)}
                aria-pressed={active}
                disabled={editing}
                onClick={() => onChange(new Set(syms))}
              >
                {p.label}
              </button>
            )
          })}
        </div>
        <input
          aria-label="Find an ETF"
          placeholder="Find an ETF…"
          value={find}
          onChange={(e) => setFind(e.target.value)}
          className={`${INPUT} w-48 py-1.5`}
        />
        <button
          type="button"
          onClick={() => setEditing((v) => !v)}
          className="rounded-lg border border-line-strong px-3 py-1.5 text-sm text-ink hover:bg-surface-2"
        >
          {editing ? 'Done editing' : 'Edit my list'}
        </button>
        {editing && saved && (
          <button
            type="button"
            className="text-sm text-accent hover:underline"
            onClick={() => saveMine(null)}
          >
            Reset my list
          </button>
        )}
        <span className="text-sm text-ink-3">
          {editing
            ? `Editing my list: ${mine.size} ETFs. Click an ETF to add or remove it.`
            : `${count} of ${etfs.length} ETFs selected`}
        </span>
      </div>
      <div className="max-h-96 space-y-3 overflow-y-auto rounded-xl border border-line p-3">
        {groups.map(([c, group]) => {
          const shown = group.filter((e) => !q || e.symbol.includes(q))
          if (shown.length === 0) return null
          const allOn = group.every((e) => on(e.symbol))
          return (
            <div key={c}>
              <div className="mb-1.5 flex items-center gap-3 text-xs text-ink-3">
                <span className="font-medium">
                  {c} ({group.filter((e) => on(e.symbol)).length}/{group.length})
                </span>
                <button
                  type="button"
                  className="text-accent hover:underline"
                  onClick={() =>
                    toggle(
                      group.map((e) => e.symbol),
                      !allOn,
                    )
                  }
                >
                  {allOn ? 'Deselect all' : 'Select all'}
                </button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {shown.map((e) => (
                  <button
                    key={e.symbol}
                    type="button"
                    title={e.name || e.symbol}
                    aria-pressed={on(e.symbol)}
                    onClick={() => toggle([e.symbol], !on(e.symbol))}
                    className={`rounded-full border px-2.5 py-0.5 text-xs transition-colors ${
                      on(e.symbol)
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

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1 text-xs text-ink-3">
      {label}
      {children}
    </label>
  )
}

/** `pin`: a strategy page. The strategy is fixed and the last run is saved and restored. */
export default function EtfTrendPlan({ pin }: { pin?: PinProps<TrendPlanRequest> }) {
  const [capital, setCapital] = useState(1_000_000)
  const [size, setSize] = useState(SIZES[0])
  const [target, setTarget] = useState(TARGETS[0])
  const etfs = useEtfs()
  const [picked, setPicked] = useState<Set<string> | null>(null) // null: all ETFs
  const [choice, setChoice] = useState<TrendChoice>({
    ...INITIAL_CHOICE,
    strategy: pin?.page ?? '',
  })
  const [toggles, setToggles] = useState<Toggles>(ALL_OFF)
  const options = useTrendOptions('etf-trend-plan')
  const [sma, setSma] = useState(50)
  const [nifty, setNifty] = useState(true)
  const [costs, setCosts] = useState(true)
  const plain = useTrendPlan()
  const kept = useSavedRun<TrendPlanRequest, TrendPlanResult>(pin?.page ?? '', 'etf')
  const restored = useRef(false)
  const alerts = useAlertSelection()
  const saveAlerts = useSaveAlertSelection()

  const restore = (req: TrendPlanRequest, page: string) => {
    setCapital(req.capital)
    setSize(req.position_pct)
    setTarget(req.target_pct)
    setPicked(req.symbols ? new Set(req.symbols) : null)
    setChoice(choiceFrom(req, page))
    setToggles(togglesFrom(req, req.nifty_filter))
    setSma(req.nifty_sma)
    setNifty(req.nifty_filter)
    setCosts(req.costs)
  }

  // Restore the controls of the saved run once, when it arrives.
  useEffect(() => {
    const req = kept.saved.data?.request
    if (!pin || !req || restored.current) return
    restored.current = true
    restore(req, pin.page)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kept.saved.data, pin?.page])

  const run = pin
    ? {
        mutate: kept.run.mutate,
        isPending: kept.run.isPending,
        isError: kept.run.isError,
        error: kept.run.error,
        data: kept.current?.result,
        capital: kept.current?.request.capital,
      }
    : {
        mutate: plain.mutate,
        isPending: plain.isPending,
        isError: plain.isError,
        error: plain.error,
        data: plain.data,
        capital: plain.variables?.capital,
      }

  const all = etfs.data ?? []
  const selected = all.filter((e) => (picked ? picked.has(e.symbol) : true)).map((e) => e.symbol)

  const buildRequest = (): TrendPlanRequest => ({
    capital,
    position_pct: size,
    target_pct: target,
    symbols: selected.length === all.length ? null : selected,
    nifty_filter: toggles.fund && nifty,
    nifty_sma: sma,
    ...effectiveChoice(choice, toggles),
    strategy: pin?.page || choice.strategy || options.data?.default_strategy || '',
    costs: toggles.fund ? costs : true, // charges always apply unless the fund rules say otherwise
  })
  const submit = () => run.mutate(buildRequest())

  usePresetBridge(pin, buildRequest, restore, restored)

  return (
    <div className="space-y-4">
      <Card title="Settings">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Starting amount (₹)">
            <input
              type="number"
              min={10000}
              step={100000}
              value={capital}
              onChange={(e) => setCapital(Number(e.target.value))}
              className={INPUT}
            />
          </Field>
          <Field label="Each trade uses (% of fund)">
            <select
              value={size}
              onChange={(e) => setSize(Number(e.target.value))}
              className={INPUT}
            >
              {SIZES.map((v) => (
                <option key={v} value={v}>
                  {v}%
                </option>
              ))}
            </select>
          </Field>
          <Field label="Sell at target">
            <select
              value={target}
              onChange={(e) => setTarget(Number(e.target.value))}
              className={INPUT}
            >
              {TARGETS.map((v) => (
                <option key={v} value={v}>
                  +{v}%
                </option>
              ))}
            </select>
          </Field>
        </div>
        <TrendOptions
          info={options.data}
          value={choice}
          onChange={setChoice}
          lockStrategy={Boolean(pin)}
          toggles={toggles}
          onToggles={setToggles}
        />
        <div className="mt-4">
          <Section
            title="Fund rules"
            enabled={toggles.fund}
            onEnabledChange={(on) => setToggles({ ...toggles, fund: on })}
            summary={`${nifty ? `Nifty > ${sma}-day SMA` : 'no market filter'} · ${costs ? 'with' : 'no'} charges`}
          >
            <div className="flex flex-wrap items-center gap-x-6 gap-y-3 text-sm text-ink-2">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={nifty}
                  onChange={(e) => setNifty(e.target.checked)}
                />
                Nifty above its
                <input
                  type="number"
                  min={2}
                  max={400}
                  value={sma}
                  onChange={(e) => setSma(Number(e.target.value))}
                  className={`${INPUT} w-20 py-1`}
                  aria-label="Nifty SMA length"
                />
                -day SMA
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={costs}
                  onChange={(e) => setCosts(e.target.checked)}
                />
                Zerodha charges
              </label>
            </div>
          </Section>
        </div>
        <EtfPicker etfs={etfs.data} error={etfs.error} picked={picked} onChange={setPicked} />
        <button
          type="button"
          onClick={submit}
          disabled={run.isPending || selected.length === 0}
          className="mt-4 rounded-lg bg-accent px-4 py-2 text-sm font-medium text-on-accent disabled:opacity-50"
        >
          {run.isPending ? 'Simulating…' : 'Run'}
        </button>
        <button
          type="button"
          onClick={() => saveAlerts.mutate(selected)}
          disabled={saveAlerts.isPending || selected.length === 0}
          className="mt-4 ml-3 rounded-lg border border-line-strong px-4 py-2 text-sm text-ink hover:bg-surface-2 disabled:opacity-50"
        >
          {saveAlerts.isPending ? 'Saving…' : 'Watch these ETFs for alerts'}
        </button>
        <p className="mt-2 text-sm text-ink-3">
          {alerts.data
            ? `Telegram alerts watch ${alerts.data.symbols.length} ETFs${
                alerts.data.enabled
                  ? '.'
                  : ', but the alert job is off (set SCHEDULE__TREND_ALERTS=true).'
              }`
            : 'Daily Telegram alerts: loading…'}{' '}
          Read-only: no order is placed.
        </p>
        {pin && kept.current && (
          <SavedNote savedAt={kept.current.saved_at} fresh={kept.run.data !== undefined} />
        )}
        {(saveAlerts.isError || alerts.isError) && (
          <ErrorBox error={saveAlerts.error ?? alerts.error} />
        )}
      </Card>
      {run.isError && <ErrorBox error={run.error} />}
      {run.data && <Results res={run.data} capital={run.capital ?? capital} />}
      {!run.data && !run.isPending && !run.isError && (
        <Empty>Pick your settings and press Run.</Empty>
      )}
    </div>
  )
}
