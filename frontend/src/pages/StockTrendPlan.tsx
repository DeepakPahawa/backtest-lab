import { useEffect, useRef, useState } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { usePresetBridge, type PinProps } from '../lib/presetBridge'
import { useSavedRun, useStocks, useStockTrendPlan, useTrendOptions } from '../api/hooks'
import type {
  SectorRow,
  StockInfo,
  StockTrendPlanRequest,
  StockTrendPlanResult,
} from '../api/types'
import {
  CHART,
  INPUT,
  TABLE,
  TABLE_WRAP,
  TD,
  TD_NUM,
  TH,
  TH_NUM,
  THEAD,
  TR,
} from '../components/styles'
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
import { IncomeChart, Ledger, ValueChart } from './EtfTrendPlan'

/** Inputs only: every result figure comes from the API. */
const SIZES = [100, 50, 33.33, 25, 20, 10, 5]

type SortKey = keyof Pick<
  SectorRow,
  'signal_win_rate_pct' | 'median_signal_pnl_pct' | 'median_days_held' | 'signals' | 'income'
>
const SORTS: { key: SortKey; label: string }[] = [
  { key: 'signal_win_rate_pct', label: 'Signal win rate' },
  { key: 'median_signal_pnl_pct', label: 'Median signal P&L %' },
  { key: 'median_days_held', label: 'Days held' },
  { key: 'signals', label: 'Signals' },
  { key: 'income', label: 'Fund income' },
]

function SectorTable({ rows }: { rows: SectorRow[] }) {
  const [sort, setSort] = useState<SortKey>('signal_win_rate_pct')
  // Fewer days is better; every other column ranks high to low. Empty values sink to the bottom.
  const dir = sort === 'median_days_held' ? 1 : -1
  const sorted = [...rows].sort((a, b) => {
    const x = a[sort] ?? (dir === 1 ? Infinity : -Infinity)
    const y = b[sort] ?? (dir === 1 ? Infinity : -Infinity)
    return dir === 1 ? x - y : y - x
  })
  const hits = sorted.filter((r) => r.signal_win_rate_pct != null)
  return (
    <Card title="Which sectors work with this strategy">
      <p className="mb-3 text-sm text-ink-3">
        Every signal is replayed as if bought at the next open, so a sector is judged on its own
        signals, not on whether the fund had a free slot, and sold by the strategy's own exits. Win
        rate: share of those signals that have exited at a profit, of those that have exited.
      </p>
      <label className="mb-3 flex items-center gap-2 text-sm text-ink-2">
        Rank by
        <select
          value={sort}
          onChange={(e) => setSort(e.target.value as SortKey)}
          className={`${INPUT} w-56 py-1`}
        >
          {SORTS.map((s) => (
            <option key={s.key} value={s.key}>
              {s.label}
            </option>
          ))}
        </select>
      </label>
      <ResponsiveContainer width="100%" height={Math.max(220, hits.length * 26)}>
        <BarChart data={hits} layout="vertical" margin={{ top: 4, right: 24, bottom: 0, left: 8 }}>
          <CartesianGrid stroke={CHART.grid} horizontal={false} />
          <XAxis
            type="number"
            domain={[0, 100]}
            tickFormatter={(v: number) => `${v}%`}
            stroke={CHART.axis}
            tick={CHART.tick}
          />
          <YAxis
            type="category"
            dataKey="sector"
            width={210}
            stroke={CHART.axis}
            tick={CHART.tick}
          />
          <Tooltip formatter={(v) => [`${num(Number(v))}%`, 'Exited signals that made money']} />
          <Bar dataKey="signal_win_rate_pct" isAnimationActive={false}>
            {hits.map((r) => (
              <Cell key={r.sector} fill="var(--accent)" />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
      <div className={`mt-4 ${TABLE_WRAP}`}>
        <table className={TABLE}>
          <thead className={THEAD}>
            <tr>
              <th className={TH}>Sector</th>
              <th className={TH_NUM}>Stocks</th>
              <th className={TH_NUM}>Signals</th>
              <th className={TH_NUM}>Win rate</th>
              <th className={TH_NUM}>Median P&amp;L %</th>
              <th className={TH_NUM}>Median days</th>
              <th className={TH_NUM}>Taken / missed</th>
              <th className={TH_NUM}>Fund trades won</th>
              <th className={TH_NUM}>Fund income</th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((r) => (
              <tr key={r.sector} className={TR}>
                <td className={TD}>{r.sector}</td>
                <td className={TD_NUM}>{r.stocks}</td>
                <td className={TD_NUM}>{num(r.signals)}</td>
                <td className={TD_NUM}>
                  {r.signal_win_rate_pct == null ? '–' : `${r.signal_win_rate_pct}%`}
                </td>
                <td className={`${TD_NUM} ${tone(r.median_signal_pnl_pct)}`}>
                  {pct(r.median_signal_pnl_pct)}
                </td>
                <td className={TD_NUM}>{num(r.median_days_held)}</td>
                <td className={TD_NUM}>
                  {r.taken} / {r.missed}
                </td>
                <td className={TD_NUM}>
                  {r.wins} / {r.closed}
                </td>
                <td className={`${TD_NUM} ${tone(r.income)}`}>{inr(r.income)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

function Results({ res, capital }: { res: StockTrendPlanResult; capital: number }) {
  return (
    <ResultTabs
      overview={<Overview res={res} capital={capital} />}
      rows={res.by_symbol}
      summary={res.signal_summary}
      exits={res.exits}
      noun="Stock"
    />
  )
}

function Overview({ res, capital }: { res: StockTrendPlanResult; capital: number }) {
  const s = res.summary
  return (
    <div className="space-y-4">
      <p className="text-sm text-ink-3">
        {res.slots} {res.slots === 1 ? 'trade' : 'trades'} open at a time · {res.stocks} stocks
        traded ({res.excluded} excluded) · {istDate(s.first_day)} to {istDate(s.last_day)}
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
          . Charges paid {inr(s.charges)}. Exits come from the strategy:{' '}
          {res.exits.join(', ') || 'none'}.
          {!res.has_stop &&
            ' It has no stop-loss, so a stock that falls stays open, marked at its latest close.'}
        </p>
      )}
      <SectorTable rows={res.by_sector} />
      <div className="grid gap-4 xl:grid-cols-2">
        <IncomeChart data={res.yearly} title="Income by year" />
        <IncomeChart data={res.monthly} title="Income by month" />
        <ValueChart data={res.monthly} capital={capital} title="Fund value, month end" />
        <ValueChart data={res.yearly} capital={capital} title="Fund value, year end" />
      </div>
      <Ledger
        trades={res.trades}
        noun="Stock"
        file="stock_trend_plan_trades.csv"
        showSector
        hiddenMissed={Math.max(0, res.missed_total - res.missed_listed)}
      />
    </div>
  )
}

function SectorPicker({
  stocks,
  picked,
  onChange,
}: {
  stocks: StockInfo[]
  picked: Set<string> | null // selected symbols; null: every stock
  onChange: (next: Set<string> | null) => void
}) {
  const [open, setOpen] = useState<Set<string>>(new Set())
  const [query, setQuery] = useState('')
  const bySector = new Map<string, StockInfo[]>()
  for (const st of stocks) bySector.set(st.sector, [...(bySector.get(st.sector) ?? []), st])
  const sectors = [...bySector.keys()].sort()
  const on = (sym: string) => (picked ? picked.has(sym) : true)
  const commit = (next: Set<string>) => onChange(next.size === stocks.length ? null : next)
  const current = () => new Set(picked ?? stocks.map((st) => st.symbol))
  const toggleStock = (sym: string) => {
    const next = current()
    if (next.has(sym)) next.delete(sym)
    else next.add(sym)
    commit(next)
  }
  const toggleSector = (sec: string) => {
    const members = bySector.get(sec) ?? []
    const next = current()
    const all = members.every((st) => next.has(st.symbol))
    for (const st of members) {
      if (all) next.delete(st.symbol)
      else next.add(st.symbol)
    }
    commit(next)
  }
  const indices = [...new Set(stocks.flatMap((st) => st.indices))]
  const membersOf = (idx: string) => stocks.filter((st) => st.indices.includes(idx))
  const toggleIndex = (idx: string) => {
    const members = membersOf(idx)
    if (picked === null) {
      // From "everything", an index means "just this index".
      commit(new Set(members.map((st) => st.symbol)))
      return
    }
    const next = current()
    const all = members.every((st) => next.has(st.symbol))
    for (const st of members) {
      if (all) next.delete(st.symbol)
      else next.add(st.symbol)
    }
    commit(next)
  }
  const toggleOpen = (sec: string) =>
    setOpen((prev) => {
      const next = new Set(prev)
      if (next.has(sec)) next.delete(sec)
      else next.add(sec)
      return next
    })
  const q = query.trim().toLowerCase()
  const match = (st: StockInfo) =>
    !q || st.symbol.toLowerCase().includes(q) || (st.industry ?? '').toLowerCase().includes(q)
  const chosen = stocks.filter((st) => on(st.symbol)).length
  const chosenSectors = sectors.filter((sec) => bySector.get(sec)?.some((st) => on(st.symbol)))
  return (
    <div className="mt-4 space-y-2">
      <div className="flex flex-wrap items-center gap-3 text-sm text-ink-3">
        <span>
          {chosen} of {stocks.length} stocks · {chosenSectors.length} of {sectors.length} sectors
        </span>
        <button
          type="button"
          className="text-accent hover:underline"
          onClick={() => onChange(null)}
        >
          Select all
        </button>
        <button
          type="button"
          className="text-accent hover:underline"
          onClick={() => onChange(new Set())}
        >
          Clear
        </button>
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Find a stock or industry"
          aria-label="Find a stock"
          className={`${INPUT} ml-auto w-56 py-1`}
        />
      </div>
      {indices.length > 0 && (
        <div className="space-y-1">
          <div className="text-xs text-ink-3">
            Indices: from all stocks, one starts that index alone; after that each adds or removes
            its stocks.
          </div>
          <div className="flex flex-wrap gap-1.5">
            {indices.map((idx) => {
              const members = membersOf(idx)
              const n = members.filter((st) => on(st.symbol)).length
              const full = n === members.length
              return (
                <button
                  key={idx}
                  type="button"
                  aria-pressed={full && picked !== null}
                  onClick={() => toggleIndex(idx)}
                  className={`rounded-full border px-2.5 py-0.5 text-xs transition-colors ${
                    full && picked !== null
                      ? 'border-accent bg-accent text-on-accent'
                      : n > 0 && picked !== null
                        ? 'border-accent bg-surface text-ink-2 hover:bg-surface-2'
                        : 'border-line bg-surface text-ink-3 hover:bg-surface-2'
                  }`}
                >
                  {idx} ({members.length})
                </button>
              )
            })}
          </div>
        </div>
      )}
      <div className="max-h-96 divide-y divide-line overflow-y-auto rounded-lg border border-line">
        {sectors.map((sec) => {
          const members = bySector.get(sec) ?? []
          const shown = members.filter(match)
          if (q && shown.length === 0) return null
          const n = members.filter((st) => on(st.symbol)).length
          const expanded = open.has(sec) || (q !== '' && shown.length > 0)
          return (
            <div key={sec}>
              <div className="flex items-center gap-2 bg-surface-2 px-3 py-1.5 text-sm">
                <input
                  type="checkbox"
                  aria-label={`Select all of ${sec}`}
                  checked={n === members.length}
                  ref={(el) => {
                    if (el) el.indeterminate = n > 0 && n < members.length
                  }}
                  onChange={() => toggleSector(sec)}
                />
                <button
                  type="button"
                  aria-expanded={expanded}
                  onClick={() => toggleOpen(sec)}
                  className="flex flex-1 items-center gap-2 text-left text-ink"
                >
                  <span className="text-ink-3">{expanded ? '▾' : '▸'}</span>
                  <span className="font-medium">{sec}</span>
                  <span className="num text-xs text-ink-3">
                    {n} of {members.length}
                  </span>
                </button>
              </div>
              {expanded && (
                <div className="grid gap-x-4 gap-y-1 px-3 py-2 sm:grid-cols-2 lg:grid-cols-4">
                  {shown.map((st) => (
                    <label key={st.symbol} className="flex items-center gap-2 text-xs text-ink-2">
                      <input
                        type="checkbox"
                        checked={on(st.symbol)}
                        onChange={() => toggleStock(st.symbol)}
                      />
                      <span className="truncate" title={st.industry ?? undefined}>
                        {st.symbol}
                      </span>
                    </label>
                  ))}
                </div>
              )}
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

/** Newest missed signals the ledger lists; older ones are only counted (keeps the page light). */
const MAX_MISSED = 1000

/** `pin`: a strategy page. The strategy is fixed and the last run is saved and restored. */
export default function StockTrendPlan({ pin }: { pin?: PinProps<StockTrendPlanRequest> }) {
  const [capital, setCapital] = useState(1_000_000)
  const [size, setSize] = useState(10)
  const [choice, setChoice] = useState<TrendChoice>({
    ...INITIAL_CHOICE,
    strategy: pin?.page ?? '',
  })
  const [toggles, setToggles] = useState<Toggles>(ALL_OFF)
  const options = useTrendOptions('stock-trend-plan')
  const [sma, setSma] = useState(50)
  const [nifty, setNifty] = useState(true)
  const [minPrice, setMinPrice] = useState(10)
  const [costs, setCosts] = useState(true)
  const [rankBy, setRankBy] = useState<'turnover' | 'momentum'>('turnover')
  const [picked, setPicked] = useState<Set<string> | null>(null) // selected symbols; null: every stock
  const stocks = useStocks()
  const plain = useStockTrendPlan()
  const kept = useSavedRun<StockTrendPlanRequest, StockTrendPlanResult>(pin?.page ?? '', 'stock')
  const restored = useRef(false)

  const restore = (req: StockTrendPlanRequest, page: string) => {
    setCapital(req.capital)
    setSize(req.position_pct)
    setPicked(req.symbols ? new Set(req.symbols) : null)
    setChoice(choiceFrom(req, page))
    setToggles(
      togglesFrom(
        req,
        req.nifty_filter || req.min_price > 0 || req.rank_by === 'momentum' || !req.costs,
      ),
    )
    setSma(req.nifty_sma)
    setNifty(req.nifty_filter)
    setMinPrice(req.min_price)
    setRankBy(req.rank_by)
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

  const buildRequest = (): StockTrendPlanRequest => ({
    capital,
    position_pct: size,
    symbols: picked ? [...picked] : null,
    sectors: null,
    min_price: toggles.fund ? minPrice : 0,
    nifty_filter: toggles.fund && nifty,
    nifty_sma: sma,
    rank_by: toggles.fund ? rankBy : 'turnover',
    max_missed: MAX_MISSED,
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
            summary={`slot to ${rankBy === 'momentum' ? 'strongest momentum' : 'most traded'} · ${nifty ? `Nifty 50 > ${sma}-day SMA` : 'no market filter'} · ${costs ? 'with' : 'no'} charges`}
          >
            <div className="flex flex-wrap items-center gap-x-6 gap-y-3 text-sm text-ink-2">
              <label className="flex items-center gap-2">
                Free slot goes to
                <select
                  value={rankBy}
                  onChange={(e) => setRankBy(e.target.value as 'turnover' | 'momentum')}
                  className={`${INPUT} py-1`}
                  aria-label="Rank same-day signals by"
                >
                  <option value="turnover">the most traded</option>
                  <option value="momentum">the strongest momentum</option>
                </select>
              </label>
              <p className="basis-full text-xs text-ink-3">
                {rankBy === 'momentum'
                  ? "Only matters when several stocks signal on the same day and there are fewer free slots than signals. Momentum = % price change of the close over the strategy's momentum look-back (Momentum look-back parameter; 126 trading days, about 6 months, if it has none), measured at the signal day's close. Strong momentum is simply the highest % gain: stocks are ranked high to low and the top ones get the slots. There is no fixed cut-off; a stock is 'strong' only relative to the others signalling that day."
                  : 'Only matters when several stocks signal on the same day and there are fewer free slots than signals. They are ranked by traded value (close x volume) on the signal day, highest first.'}
              </p>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={nifty}
                  onChange={(e) => setNifty(e.target.checked)}
                />
                Nifty 50 above its
                <input
                  type="number"
                  min={2}
                  max={400}
                  value={sma}
                  onChange={(e) => setSma(Number(e.target.value))}
                  className={`${INPUT} w-20 py-1`}
                  aria-label="Nifty 50 SMA length"
                />
                -day SMA
              </label>
              <label className="flex items-center gap-2">
                Ignore stocks closing below ₹
                <input
                  type="number"
                  min={0}
                  value={minPrice}
                  onChange={(e) => setMinPrice(Number(e.target.value))}
                  className={`${INPUT} w-20 py-1`}
                  aria-label="Minimum price"
                />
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
        {stocks.error ? (
          <ErrorBox error={stocks.error} />
        ) : stocks.data ? (
          <SectorPicker stocks={stocks.data} picked={picked} onChange={setPicked} />
        ) : (
          <p className="mt-4 text-sm text-ink-3">Loading stocks…</p>
        )}
        <button
          type="button"
          onClick={submit}
          disabled={run.isPending || picked?.size === 0}
          className="mt-4 rounded-lg bg-accent px-4 py-2 text-sm font-medium text-on-accent disabled:opacity-50"
        >
          {run.isPending ? 'Simulating…' : 'Run'}
        </button>
        {pin && kept.current && (
          <SavedNote savedAt={kept.current.saved_at} fresh={kept.run.data !== undefined} />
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
