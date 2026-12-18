import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { useVolumeProfile, useVolumeSymbols } from '../api/hooks'
import type { VolumePeriodProfile, VolumeProfileResult } from '../api/types'
import {
  CHART,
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
  badge,
  pill,
} from '../components/styles'
import { Card, Empty, ErrorBox, Loading, Stat, StatGrid } from '../components/ui'
import { int, istDate, num, pct, tone } from '../lib/format'

/** Inputs only: the choices offered in the pickers. */
const PERIODS = ['day', 'week', 'month'] as const
type Period = (typeof PERIODS)[number]
const COUNTS: Record<Period, number[]> = {
  day: [5, 10, 20, 40],
  week: [4, 8, 13, 26],
  month: [3, 6, 12, 24],
}
const ROWS = [24, 40, 60, 100]
const VALUE_AREAS = [60, 70, 80]

const SOURCE_NOTE: Record<string, string> = {
  '5min': '5-minute bars: accurate',
  '1H': 'Hourly bars: good',
  '1D': 'Daily bars: rough',
}

/** A price level with paise: inr() rounds to whole rupees, too coarse for ETF levels. */
const price = (v: number | null | undefined): string => (v == null ? num(v) : `₹${num(v)}`)

const range = (p: VolumePeriodProfile): string =>
  p.start === p.end ? istDate(p.start) : `${istDate(p.start)} – ${istDate(p.end)}`

function Levels({ r }: { r: VolumeProfileResult }) {
  const l = r.levels
  if (!l) {
    return (
      <Card title="Levels to watch">
        <Empty>
          No complete {r.period} with a usable profile in this range
          {r.period === 'day' ? ' (a day needs 5-minute or hourly bars)' : ''}.
        </Empty>
      </Card>
    )
  }
  const span =
    l.period_start === l.period_end
      ? istDate(l.period_start)
      : `${istDate(l.period_start)} – ${istDate(l.period_end)}`
  return (
    <Card
      title={`Levels to watch · last complete ${r.period} (${span})`}
      action={
        <span className="text-xs text-ink-3">
          {l.last_is_close ? 'Close' : 'Price'} as of {istDate(l.last_date)}
        </span>
      }
    >
      <StatGrid>
        <Stat
          label={l.last_is_close ? 'Last close' : 'Latest price (session open)'}
          value={price(l.last_close)}
        />
        <Stat label="POC (most volume)" value={price(l.poc)} className="text-accent" />
        <Stat label="Value area high" value={price(l.vah)} />
        <Stat label="Value area low" value={price(l.val)} />
        <Stat
          label={l.last_is_close ? 'Close vs POC' : 'Price vs POC'}
          value={pct(l.close_vs_poc_pct)}
          className={tone(l.close_vs_poc_pct)}
        />
        <Stat label={l.last_is_close ? 'Close is' : 'Price is'} value={l.position} />
      </StatGrid>
      <p className="mt-3 text-xs text-ink-3">
        The value area holds {num(r.value_area_pct)}% of that {r.period}'s volume around the POC.
        Above the POC it tends to act as support, below it as resistance.
      </p>
    </Card>
  )
}

function PriceChart({ r }: { r: VolumeProfileResult }) {
  // Each daily bar carries the levels of the period it belongs to (display only).
  const data = useMemo(() => {
    const out = []
    for (const d of r.daily) {
      const p = r.profiles.find((x) => d.date >= x.start && d.date <= x.end)
      out.push({ date: d.date, close: d.close, poc: p?.poc, vah: p?.vah, val: p?.val })
    }
    return out
  }, [r])
  const dots = r.period === 'day'
  return (
    <Card title={`Daily close with each ${r.period}'s POC and value area`}>
      <ResponsiveContainer width="100%" height={280}>
        <ComposedChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
          <CartesianGrid stroke={CHART.grid} vertical={false} />
          <XAxis
            dataKey="date"
            tickFormatter={(v: string) => istDate(v)}
            minTickGap={48}
            stroke={CHART.axis}
            tick={CHART.tick}
          />
          <YAxis
            domain={['auto', 'auto']}
            tickFormatter={(v: number) => num(v)}
            width={64}
            stroke={CHART.axis}
            tick={CHART.tick}
          />
          <Tooltip
            formatter={(v, name) => [price(Number(v)), String(name)]}
            labelFormatter={(l) => istDate(String(l))}
            contentStyle={{ background: 'var(--chart-tip)', border: '1px solid var(--border)' }}
          />
          <Line
            name="VAH"
            dataKey="vah"
            type="stepAfter"
            stroke="var(--ink-4)"
            strokeDasharray="4 3"
            dot={dots}
            isAnimationActive={false}
          />
          <Line
            name="VAL"
            dataKey="val"
            type="stepAfter"
            stroke="var(--ink-4)"
            strokeDasharray="4 3"
            dot={dots}
            isAnimationActive={false}
          />
          <Line
            name="POC"
            dataKey="poc"
            type="stepAfter"
            stroke="var(--marigold)"
            strokeWidth={2}
            dot={dots}
            isAnimationActive={false}
          />
          <Line
            name="Close"
            dataKey="close"
            stroke="var(--accent)"
            strokeWidth={1.75}
            dot={false}
            isAnimationActive={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
      <p className="mt-2 text-xs text-ink-3">
        Gold: POC · dashed: value area high and low · blue: close.
      </p>
    </Card>
  )
}

function ProfileChart({ p, period }: { p: VolumePeriodProfile; period: Period }) {
  // Highest price on top.
  const data = [...p.rows].reverse().map((row) => ({
    price: (row.low + row.high) / 2,
    label: `${num(row.low)} – ${num(row.high)}`,
    volume: row.volume,
    va: row.in_value_area,
  }))
  const pocMid = p.poc
  return (
    <Card
      title={`Volume at price · ${range(p)}`}
      action={
        <span className={badge(p.source === '1D' ? 'pending' : 'ok')}>
          {SOURCE_NOTE[p.source] ?? p.source}
        </span>
      }
    >
      {data.length === 0 ? (
        <Empty>
          No profile for this {period}: only one daily bar is stored for it, which says nothing
          about where the volume traded. Fetch 5-minute or hourly bars to see it.
        </Empty>
      ) : (
        <>
          <ResponsiveContainer width="100%" height={Math.max(260, data.length * 12)}>
            <BarChart
              data={data}
              layout="vertical"
              margin={{ top: 4, right: 16, bottom: 0, left: 8 }}
              barCategoryGap={1}
            >
              <CartesianGrid stroke={CHART.grid} horizontal={false} />
              <XAxis
                type="number"
                tickFormatter={(v: number) => int(v)}
                stroke={CHART.axis}
                tick={CHART.tick}
              />
              <YAxis
                type="category"
                dataKey="price"
                tickFormatter={(v: number) => num(v)}
                width={72}
                interval="preserveStartEnd"
                stroke={CHART.axis}
                tick={CHART.tick}
              />
              <Tooltip
                formatter={(v) => [int(Number(v)), 'Volume']}
                labelFormatter={(_, items) => String(items?.[0]?.payload?.label ?? '')}
                contentStyle={{
                  background: 'var(--chart-tip)',
                  border: '1px solid var(--border)',
                }}
              />
              <Bar dataKey="volume" isAnimationActive={false}>
                {data.map((d) => (
                  <Cell
                    key={d.label}
                    fill={
                      pocMid != null && d.price === pocMid
                        ? 'var(--marigold)'
                        : d.va
                          ? 'var(--accent)'
                          : 'var(--border-strong)'
                    }
                  />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
          <p className="mt-2 text-xs text-ink-3">
            Gold: POC {price(p.poc)} · blue: value area {price(p.val)} – {price(p.vah)} · grey:
            outside it. {int(p.bars)} bars, total volume {int(p.volume)}.
          </p>
        </>
      )}
    </Card>
  )
}

function PeriodTable({
  r,
  selected,
  onSelect,
}: {
  r: VolumeProfileResult
  selected: number
  onSelect: (i: number) => void
}) {
  const rows = r.profiles.map((p, i) => ({ p, i })).reverse()
  return (
    <Card
      title={`Every ${r.period}, newest first`}
      action={<span className="text-xs text-ink-3">Click a row to see its profile</span>}
    >
      <div className={TABLE_WRAP}>
        <table className={TABLE}>
          <thead className={THEAD}>
            <tr>
              <th className={TH}>Period</th>
              <th className={TH}>Bars used</th>
              <th className={TH_NUM}>Open</th>
              <th className={TH_NUM}>High</th>
              <th className={TH_NUM}>Low</th>
              <th className={TH_NUM}>Close</th>
              <th className={TH_NUM}>VAL</th>
              <th className={TH_NUM}>POC</th>
              <th className={TH_NUM}>VAH</th>
              <th className={TH_NUM}>Close vs POC</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ p, i }) => {
              const vsPoc = p.poc == null ? null : (p.close / p.poc - 1) * 100
              return (
                <tr
                  key={p.start}
                  onClick={() => onSelect(i)}
                  aria-selected={i === selected}
                  className={`${TR} cursor-pointer ${i === selected ? 'bg-surface-2' : ''}`}
                >
                  <td className={TD}>
                    {range(p)}
                    {!p.complete && <span className={`${badge('running')} ml-2`}>in progress</span>}
                  </td>
                  <td className={TD}>
                    <span className={badge(p.source === '1D' ? 'pending' : 'ok')}>{p.source}</span>
                  </td>
                  <td className={TD_NUM}>{num(p.open)}</td>
                  <td className={TD_NUM}>{num(p.high)}</td>
                  <td className={TD_NUM}>{num(p.low)}</td>
                  <td className={TD_NUM}>{num(p.close)}</td>
                  <td className={TD_NUM}>{num(p.val)}</td>
                  <td className={`${TD_NUM} font-semibold`}>{num(p.poc)}</td>
                  <td className={TD_NUM}>{num(p.vah)}</td>
                  <td className={`${TD_NUM} ${tone(vsPoc)}`}>{pct(vsPoc)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

export default function VolumeProfile() {
  const symbols = useVolumeSymbols()
  const [params, setParams] = useSearchParams()
  const symbol = (params.get('symbol') ?? '').toUpperCase()
  const [draft, setDraft] = useState(symbol)
  const [period, setPeriod] = useState<Period>('month')
  const [count, setCount] = useState(COUNTS.month[1])
  const [rows, setRows] = useState(40)
  const [va, setVa] = useState(70)
  const [end, setEnd] = useState('')
  const [picked, setPicked] = useState<number | null>(null)
  const profile = useVolumeProfile({
    symbol,
    period,
    count,
    rows,
    value_area_pct: va,
    ...(end ? { end } : {}),
  })

  const info = symbols.data?.find((s) => s.symbol === symbol)
  const submit = (s: string) => {
    const next = s.trim().toUpperCase()
    setPicked(null)
    setParams(next ? { symbol: next } : {})
  }
  const choosePeriod = (p: Period) => {
    setPeriod(p)
    setCount(COUNTS[p][1])
    setPicked(null)
  }
  const r = profile.data
  const selected = r ? Math.min(picked ?? r.profiles.length - 1, r.profiles.length - 1) : 0

  return (
    <div className="space-y-4">
      <Card>
        <form
          className="flex flex-wrap items-center gap-3"
          onSubmit={(e) => {
            e.preventDefault()
            submit(draft)
          }}
        >
          <input
            list="vp-symbols"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={() => draft.trim().toUpperCase() !== symbol && submit(draft)}
            placeholder="Symbol, e.g. RELIANCE"
            aria-label="Symbol"
            className={`${INPUT} w-56 uppercase`}
          />
          <datalist id="vp-symbols">
            {(symbols.data ?? []).map((s) => (
              <option key={s.symbol} value={s.symbol}>
                {s.has_5min ? '5min + daily' : s.has_1h ? 'hourly + daily' : 'daily only'}
              </option>
            ))}
          </datalist>
          <div className={PILL_GROUP} role="group" aria-label="Period">
            {PERIODS.map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => choosePeriod(p)}
                className={pill(period === p)}
              >
                {p}
              </button>
            ))}
          </div>
          <label className="flex items-center gap-2 text-sm text-ink-2">
            Last
            <select
              aria-label="How many periods"
              value={count}
              onChange={(e) => setCount(Number(e.target.value))}
              className={`${INPUT} py-1.5`}
            >
              {COUNTS[period].map((n) => (
                <option key={n} value={n}>
                  {n} {period}s
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 text-sm text-ink-2">
            Rows
            <select
              aria-label="Price rows"
              value={rows}
              onChange={(e) => setRows(Number(e.target.value))}
              className={`${INPUT} py-1.5`}
            >
              {ROWS.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 text-sm text-ink-2">
            Value area
            <select
              aria-label="Value area percent"
              value={va}
              onChange={(e) => setVa(Number(e.target.value))}
              className={`${INPUT} py-1.5`}
            >
              {VALUE_AREAS.map((n) => (
                <option key={n} value={n}>
                  {n}%
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 text-sm text-ink-2">
            As of
            <input
              type="date"
              aria-label="As of date"
              value={end}
              onChange={(e) => {
                setEnd(e.target.value)
                setPicked(null)
              }}
              className={`${INPUT} py-1.5`}
            />
          </label>
        </form>
        {info && (
          <p className="mt-2 text-xs text-ink-3">
            Stored for {info.symbol}: daily bars {istDate(info.first)} – {istDate(info.last)}
            {info.has_5min ? ', some 5-minute days' : ''}
            {info.has_1h ? ', hourly bars' : ''}. Each period uses the finest bars that cover all of
            its days.
          </p>
        )}
        {symbols.error != null && <ErrorBox error={symbols.error} />}
      </Card>

      {symbol === '' && <Empty>Pick a symbol to see at which prices its volume traded.</Empty>}
      {symbol !== '' && profile.isLoading && <Loading />}
      {symbol !== '' && profile.error != null && <ErrorBox error={profile.error} />}
      {r && symbol !== '' && r.profiles.length > 0 && (
        <>
          <Levels r={r} />
          <div className="grid gap-4 xl:grid-cols-[3fr_2fr]">
            <PriceChart r={r} />
            <ProfileChart p={r.profiles[selected]} period={r.period} />
          </div>
          <PeriodTable r={r} selected={selected} onSelect={setPicked} />
        </>
      )}
    </div>
  )
}
