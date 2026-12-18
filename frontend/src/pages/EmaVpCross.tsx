/**
 * EMA Cross + Volume: the any_ema_vp_cross strategy on one stock or ETF. The page sends the
 * symbol, params, years, capital and charges; the server runs the backtest and returns the
 * chart rows, every EMA cross with the result of each check, the trades and the equity curve.
 */
import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router'
import {
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Scatter,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { useEmaVpCross, useEmaVpSymbols, usePlugins } from '../api/hooks'
import type { EmaVpCross, EmaVpCrossResult } from '../api/types'
import { ParamInput } from '../components/TrendOptions'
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
import { Card, Empty, ErrorBox, Stat, StatGrid } from '../components/ui'
import { inr, int, istDate, num, pct, tone } from '../lib/format'

const STRATEGY = 'any_ema_vp_cross'
/** Inputs only: which symbols the picker lists. */
const KINDS = [
  { id: 'all', label: 'All' },
  { id: 'stock', label: 'Stocks' },
  { id: 'etf', label: 'ETFs' },
] as const
type Kind = (typeof KINDS)[number]['id']
/** The switches and thresholds shown first; the other params follow. */
const MAIN_PARAMS = ['use_div', 'use_vp', 'vol_mult', 'setup_bars', 'fast', 'slow']

type Params = Record<string, number | string | boolean>

function Labelled({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1 text-xs text-ink-3">
      {label}
      {children}
    </label>
  )
}

function Check({ on, enabled }: { on: boolean; enabled: boolean }) {
  if (!enabled) return <span className="text-ink-4">off</span>
  return on ? <span className="text-gain">✓</span> : <span className="text-loss">✗</span>
}

function PriceChart({ r }: { r: EmaVpCrossResult }) {
  const data = useMemo(() => {
    const go = new Set(r.crosses.filter((c) => c.go).map((c) => c.time))
    const buys = new Map(r.trades.map((t) => [t.entry_time, t.entry_price]))
    const sells = new Map(
      r.trades.filter((t) => t.exit_time).map((t) => [t.exit_time!, t.exit_price]),
    )
    return r.bars.map((b) => ({
      ...b,
      go: go.has(b.time) ? b.close : null,
      buy: buys.get(b.time) ?? null,
      sell: sells.get(b.time) ?? null,
    }))
  }, [r])
  return (
    <div className="h-96">
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 8 }}>
          <CartesianGrid stroke={CHART.grid} vertical={false} />
          <XAxis dataKey="time" tickFormatter={istDate} tick={CHART.tick} minTickGap={60} />
          <YAxis domain={['auto', 'auto']} tick={CHART.tick} width={70} />
          <Tooltip
            labelFormatter={(v) => istDate(String(v))}
            formatter={(v, name) => [v == null ? '—' : num(Number(v)), name]}
          />
          <Line
            dataKey="vah"
            name="VAH"
            stroke="var(--ink-4)"
            strokeDasharray="3 3"
            dot={false}
            type="stepAfter"
            isAnimationActive={false}
          />
          <Line
            dataKey="poc"
            name="POC"
            stroke="var(--marigold)"
            dot={false}
            type="stepAfter"
            isAnimationActive={false}
          />
          <Line
            dataKey="val"
            name="VAL"
            stroke="var(--ink-4)"
            strokeDasharray="3 3"
            dot={false}
            type="stepAfter"
            isAnimationActive={false}
          />
          <Line
            dataKey="close"
            name="Close"
            stroke="var(--ink-2)"
            dot={false}
            isAnimationActive={false}
          />
          <Line
            dataKey="ema_fast"
            name={`EMA ${r.params.fast}`}
            stroke={CHART.line}
            dot={false}
            isAnimationActive={false}
          />
          <Line
            dataKey="ema_slow"
            name={`EMA ${r.params.slow}`}
            stroke={CHART.loss}
            dot={false}
            isAnimationActive={false}
          />
          <Scatter dataKey="go" name="Go cross" fill="var(--warn)" isAnimationActive={false} />
          <Scatter
            dataKey="buy"
            name="Buy"
            fill="var(--gain)"
            shape="triangle"
            isAnimationActive={false}
          />
          <Scatter
            dataKey="sell"
            name="Sell"
            fill="var(--loss)"
            shape="diamond"
            isAnimationActive={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  )
}

function CrossTable({ r }: { r: EmaVpCrossResult }) {
  const useDiv = Number(r.params.use_div) >= 1
  const useVp = Number(r.params.use_vp) >= 1
  const useVol = Number(r.params.vol_mult) > 0
  const rows: EmaVpCross[] = [...r.crosses].reverse()
  const go = r.crosses.filter((c) => c.go).length
  return (
    <Card
      title={`Every EMA ${r.params.fast}/${r.params.slow} cross up · ${int(go)} of ${int(r.crosses.length)} passed`}
      action={<span className="text-xs text-ink-3">newest first</span>}
    >
      {rows.length === 0 ? (
        <Empty>No EMA cross up in these years.</Empty>
      ) : (
        <div className={`${TABLE_WRAP} max-h-96`}>
          <table className={TABLE}>
            <thead className={THEAD}>
              <tr>
                <th className={TH}>Cross (signal day)</th>
                <th className={TH_NUM}>Close</th>
                <th className={TH_NUM}>Setup low</th>
                <th className={TH_NUM}>Peak volume ×</th>
                <th className={TH}>RSI divergence</th>
                <th className={TH}>Low in value area</th>
                <th className={TH}>Volume</th>
                <th className={TH}>Liquid</th>
                <th className={TH}>Result</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => (
                <tr key={c.time} className={TR}>
                  <td className={TD}>{istDate(c.time)}</td>
                  <td className={TD_NUM}>{num(c.close)}</td>
                  <td className={TD_NUM}>{num(c.setup_low)}</td>
                  <td className={TD_NUM}>{num(c.vol_ratio)}</td>
                  <td className={TD}>
                    <Check on={c.divergence} enabled={useDiv} />
                  </td>
                  <td className={TD}>
                    <Check on={c.vp_level} enabled={useVp} />
                  </td>
                  <td className={TD}>
                    <Check on={c.volume} enabled={useVol} />
                  </td>
                  <td className={TD}>
                    <Check on={c.liquid} enabled />
                  </td>
                  <td className={TD}>
                    <span className={badge(c.go ? 'success' : '')}>{c.go ? 'Go' : 'Skip'}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

function Trades({ r }: { r: EmaVpCrossResult }) {
  return (
    <Card title={`Trades · ${int(r.trades.length)}`}>
      {r.trades.length === 0 ? (
        <Empty>No trade: no EMA cross passed every check in these years.</Empty>
      ) : (
        <div className={TABLE_WRAP}>
          <table className={TABLE}>
            <thead className={THEAD}>
              <tr>
                <th className={TH}>Entry</th>
                <th className={TH_NUM}>Entry price</th>
                <th className={TH}>Exit</th>
                <th className={TH_NUM}>Exit price</th>
                <th className={TH_NUM}>Qty</th>
                <th className={TH_NUM}>Net P&amp;L</th>
                <th className={TH_NUM}>Return</th>
                <th className={TH}>Exit reason</th>
              </tr>
            </thead>
            <tbody>
              {[...r.trades].reverse().map((t) => (
                <tr key={t.entry_time} className={TR}>
                  <td className={TD}>{istDate(t.entry_time)}</td>
                  <td className={TD_NUM}>{num(t.entry_price)}</td>
                  <td className={TD}>{t.exit_time ? istDate(t.exit_time) : 'open'}</td>
                  <td className={TD_NUM}>{num(t.exit_price)}</td>
                  <td className={TD_NUM}>{int(t.quantity)}</td>
                  <td className={`${TD_NUM} ${tone(t.net_pnl)}`}>{inr(t.net_pnl)}</td>
                  <td className={`${TD_NUM} ${tone(t.return_pct)}`}>{pct(t.return_pct)}</td>
                  <td className={TD}>{t.exit_reason ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

function EquityChart({ r }: { r: EmaVpCrossResult }) {
  if (r.equity.length === 0) return null
  return (
    <Card title="Fund value">
      <div className="h-56">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={r.equity} margin={{ top: 8, right: 8, bottom: 0, left: 8 }}>
            <CartesianGrid stroke={CHART.grid} vertical={false} />
            <XAxis dataKey="time" tickFormatter={istDate} tick={CHART.tick} minTickGap={60} />
            <YAxis domain={['auto', 'auto']} tick={CHART.tick} width={80} tickFormatter={inr} />
            <Tooltip
              labelFormatter={(v) => istDate(String(v))}
              formatter={(v) => [inr(Number(v)), 'Fund']}
            />
            <Line dataKey="equity" stroke={CHART.line} dot={false} isAnimationActive={false} />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </Card>
  )
}

function Result({ r }: { r: EmaVpCrossResult }) {
  const s = r.summary
  return (
    <div className="space-y-4">
      <p className="text-sm text-ink-3">
        {r.symbol} ({r.kind}) · {istDate(r.first_day)} – {istDate(r.last_day)} · saved as run{' '}
        <a className="text-accent underline" href={`/runs/${r.run_id}`}>
          {r.run_id.slice(0, 8)}
        </a>
      </p>
      {r.notes.map((n) => (
        <p key={n} className="rounded-lg bg-warn-soft px-3 py-2 text-sm text-ink">
          {n}
        </p>
      ))}
      <StatGrid>
        <Stat label="Trades" value={int(s.trades)} />
        <Stat label="Win rate" value={pct(s.win_rate)} />
        <Stat label="Net P&L" value={inr(s.net_pnl)} className={tone(s.net_pnl)} />
        <Stat
          label="Total return"
          value={pct(s.total_return_pct)}
          className={tone(s.total_return_pct)}
        />
        <Stat label="CAGR" value={pct(s.cagr_pct)} className={tone(s.cagr_pct)} />
        <Stat label="Max drawdown" value={pct(s.max_drawdown_pct)} className="text-loss" />
        <Stat label="Profit factor" value={num(s.profit_factor)} />
        <Stat label="Buy & hold return" value={pct(s.benchmark_bh_return_pct)} />
      </StatGrid>
      <Card title="Price, EMAs and last month's value area (VAL · POC · VAH)">
        <PriceChart r={r} />
      </Card>
      <CrossTable r={r} />
      <Trades r={r} />
      <EquityChart r={r} />
    </div>
  )
}

export default function EmaVpCross() {
  const symbols = useEmaVpSymbols()
  const plugins = usePlugins('strategies')
  const run = useEmaVpCross()
  const [search, setSearch] = useSearchParams()
  const [symbol, setSymbol] = useState((search.get('symbol') ?? '').toUpperCase())
  const [kind, setKind] = useState<Kind>('all')
  const [params, setParams] = useState<Params>({})
  const [startYear, setStartYear] = useState<number | null>(null)
  const [endYear, setEndYear] = useState<number | null>(null)
  const [capital, setCapital] = useState(1_000_000)
  const [costs, setCosts] = useState(true)

  const listed = (symbols.data ?? []).filter((s) => kind === 'all' || s.kind === kind)
  const info = symbols.data?.find((s) => s.symbol === symbol)
  const first = info?.first ? Number(info.first.slice(0, 4)) : null
  const last = info?.last ? Number(info.last.slice(0, 4)) : null
  const years = first && last ? Array.from({ length: last - first + 1 }, (_, i) => first + i) : []
  const schema = plugins.data?.strategies?.find((p) => p.name === STRATEGY)?.params_schema
  const props = Object.entries(schema?.properties ?? {}).sort(
    ([a], [b]) => (MAIN_PARAMS.indexOf(a) + 1 || 99) - (MAIN_PARAMS.indexOf(b) + 1 || 99),
  )

  const submit = () => {
    if (!symbol) return
    setSearch({ symbol })
    run.mutate({
      symbol,
      strategy_params: params,
      start_year: startYear,
      end_year: endYear,
      capital,
      costs,
    })
  }

  const yearSelect = (
    label: string,
    value: number | null,
    set: (v: number | null) => void,
    blank: string,
  ) => (
    <Labelled label={label}>
      <select
        value={value ?? ''}
        onChange={(e) => set(e.target.value === '' ? null : Number(e.target.value))}
        className={INPUT}
        aria-label={label}
      >
        <option value="">{blank}</option>
        {years.map((y) => (
          <option key={y} value={y}>
            {y}
          </option>
        ))}
      </select>
    </Labelled>
  )

  return (
    <div className="space-y-4">
      <Card title="Settings">
        <div className="space-y-4">
          <div className="flex flex-wrap items-end gap-4">
            <div className={PILL_GROUP} role="group" aria-label="Symbols listed">
              {KINDS.map((k) => (
                <button
                  key={k.id}
                  type="button"
                  className={pill(kind === k.id)}
                  onClick={() => setKind(k.id)}
                >
                  {k.label} (
                  {int(
                    (symbols.data ?? []).filter((s) => k.id === 'all' || s.kind === k.id).length,
                  )}
                  )
                </button>
              ))}
            </div>
            <Labelled label="Stock or ETF">
              <input
                list="evc-symbols"
                value={symbol}
                onChange={(e) => setSymbol(e.target.value.trim().toUpperCase())}
                placeholder="e.g. RELIANCE or NIFTYBEES"
                aria-label="Symbol"
                className={`${INPUT} w-64`}
              />
              <datalist id="evc-symbols">
                {listed.map((s) => (
                  <option key={s.symbol} value={s.symbol}>
                    {s.kind.toUpperCase()} {s.name}
                  </option>
                ))}
              </datalist>
            </Labelled>
            {yearSelect('From year', startYear, setStartYear, 'First stored year')}
            {yearSelect('To year', endYear, setEndYear, 'Last stored year')}
            <Labelled label="Starting amount (₹)">
              <input
                type="number"
                min={1}
                value={capital}
                onChange={(e) => setCapital(Number(e.target.value))}
                className={`${INPUT} w-36`}
                aria-label="Starting amount"
              />
            </Labelled>
            <label className="flex items-center gap-2 pb-2 text-sm text-ink-2">
              <input type="checkbox" checked={costs} onChange={(e) => setCosts(e.target.checked)} />
              Zerodha charges
            </label>
          </div>
          {info && (
            <p className="text-xs text-ink-3">
              {info.symbol} · {info.kind}
              {info.name ? ` · ${info.name}` : ''} · daily bars {istDate(info.first)} –{' '}
              {istDate(info.last)}
            </p>
          )}
          <p className="text-xs text-ink-3">
            Buy at the next open when EMA fast crosses above EMA slow and, within the setup bars up
            to the cross: a bullish RSI divergence (use_div), the setup low inside last month's
            Volume Profile value area (use_vp), and a bar with volume ≥ vol_mult × its average. Sell
            on the cross back down or the ATR stop. Set a switch to 0 to drop that check.
          </p>
          {props.length > 0 && (
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {props.map(([name, s]) => (
                <ParamInput
                  key={name}
                  name={name}
                  schema={s}
                  value={(params[name] ?? s.default ?? '') as number | string | boolean}
                  onChange={(v) => setParams({ ...params, [name]: v })}
                />
              ))}
            </div>
          )}
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={submit}
              disabled={!symbol || run.isPending}
              className="rounded-lg bg-accent px-4 py-2 text-sm font-medium text-on-accent disabled:opacity-50"
            >
              {run.isPending ? 'Running…' : 'Run'}
            </button>
            {Object.keys(params).length > 0 && (
              <button
                type="button"
                className="text-sm text-ink-3 underline"
                onClick={() => setParams({})}
              >
                Reset params
              </button>
            )}
          </div>
          {symbols.error != null && <ErrorBox error={symbols.error} />}
        </div>
      </Card>
      {run.error != null && <ErrorBox error={run.error} />}
      {!run.data && !run.isPending && run.error == null && (
        <Empty>Pick a stock or ETF and press Run.</Empty>
      )}
      {run.data && <Result r={run.data} />}
    </div>
  )
}
