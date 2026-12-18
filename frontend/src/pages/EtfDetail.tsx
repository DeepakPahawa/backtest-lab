import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router'
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { useEtfDetail, useEtfs } from '../api/hooks'
import type { EtfDetail as Detail } from '../api/types'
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
  pill,
} from '../components/styles'
import { Card, Empty, ErrorBox, Loading, Stat, StatGrid } from '../components/ui'
import { inr, int, istDate, num, pct, tone } from '../lib/format'
import EtfScreener from './EtfScreener'

const TABS = ['Detail', 'Screener'] as const
type Tab = (typeof TABS)[number]

/** Input only: the rupee amount the trade ticket is sized for. */
const DEFAULT_AMOUNT = 100000
const HOLDING_ROWS = 25

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs text-ink-3">{label}</dt>
      <dd className="num text-sm text-ink">{value || '–'}</dd>
    </div>
  )
}

function Header({ d }: { d: Detail }) {
  const p = d.profile
  return (
    <Card title={`${p.symbol} · ${p.name}`}>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-3 lg:grid-cols-6">
        <Fact label="Underlying" value={p.underlying} />
        <Fact label="Class" value={p.asset_class} />
        <Fact label="ISIN" value={p.isin} />
        <Fact label="Listed" value={p.listed ? istDate(p.listed) : ''} />
        <Fact label="Market lot" value={p.lot == null ? '' : String(p.lot)} />
        <Fact label="Face value" value={p.face_value == null ? '' : inr(p.face_value)} />
      </dl>
    </Card>
  )
}

function Pricing({ d }: { d: Detail }) {
  const { live, market: m } = d
  // Premium: positive = trades above NAV (you pay more than the fund is worth).
  return (
    <Card
      title="Price and NAV"
      action={
        <span className="text-xs text-ink-3">
          {live.available
            ? `NSE${live.as_of ? ` · ${live.as_of}` : ''}`
            : `Live NAV unavailable: ${live.reason ?? 'unknown'}`}
        </span>
      }
    >
      <StatGrid>
        <Stat label="Last price" value={inr(live.price ?? m.last_close)} />
        <Stat label="NAV" value={inr(live.nav)} />
        <Stat
          label="Premium / discount to NAV"
          value={pct(live.premium_pct)}
          className={tone(live.premium_pct)}
        />
        <Stat
          label="Day change"
          value={pct(live.change_pct ?? m.change_pct)}
          className={tone(live.change_pct ?? m.change_pct)}
        />
        <Stat label="52-week high" value={inr(m.high_52w)} />
        <Stat label="52-week low" value={inr(m.low_52w)} />
        <Stat label="Position in 52-week range" value={pct(m.range_position_pct)} />
        <Stat label="Last stored bar" value={m.last_date ? istDate(m.last_date) : '–'} />
      </StatGrid>
      {m.stale_days != null && m.stale_days > 4 && (
        <p className="mt-2 text-xs text-warn">
          The last stored daily bar is {m.stale_days} days old; the stats above lag the market.
        </p>
      )}
      {m.history.length > 0 && (
        <div className="mt-4">
          <ResponsiveContainer width="100%" height={220}>
            <LineChart data={m.history} margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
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
                formatter={(v) => [inr(Number(v)), 'Close']}
                labelFormatter={(l) => istDate(String(l))}
              />
              <Line
                dataKey="close"
                stroke="var(--accent)"
                dot={false}
                strokeWidth={1.75}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
    </Card>
  )
}

function Liquidity({ d }: { d: Detail }) {
  const m = d.market
  return (
    <Card title="Liquidity (20 stored sessions)">
      <StatGrid>
        <Stat label="Average volume (units)" value={int(m.avg_volume_20d)} />
        <Stat label="Average traded value" value={inr(m.avg_traded_value_20d)} />
        <Stat label="Live volume today" value={int(d.live.volume)} />
        <Stat label="Previous close" value={inr(m.prev_close)} />
      </StatGrid>
    </Card>
  )
}

function Holdings({ d }: { d: Detail }) {
  const h = d.holdings
  const [all, setAll] = useState(false)
  const rows = all ? h.rows : h.rows.slice(0, HOLDING_ROWS)
  return (
    <Card
      title={`Underlying assets · ${h.underlying || '–'}`}
      action={
        h.rows.length > 0 && <span className="text-xs text-ink-3">{h.rows.length} stocks</span>
      }
    >
      <p className="mb-3 text-sm text-ink-2">{h.note}</p>
      {h.reason && <p className="mb-3 text-xs text-warn">{h.reason}</p>}
      {h.rows.length === 0 ? (
        <Empty>{h.basis === 'PHYSICAL_METAL' ? h.underlying : 'No holdings to list.'}</Empty>
      ) : (
        <>
          <div className={TABLE_WRAP}>
            <table className={TABLE}>
              <thead className={THEAD}>
                <tr>
                  <th className={TH}>Stock</th>
                  <th className={TH}>Name</th>
                  <th className={TH_NUM}>Weight</th>
                  <th className={TH_NUM}>Price</th>
                  <th className={TH_NUM}>Day</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.symbol} className="border-t border-line">
                    <td className={`${TD} font-medium`}>{r.symbol}</td>
                    <td className={`${TD} text-ink-2`}>{r.name}</td>
                    <td className={TD_NUM}>{pct(r.weight_pct)}</td>
                    <td className={TD_NUM}>{inr(r.price)}</td>
                    <td className={`${TD_NUM} ${tone(r.change_pct)}`}>{pct(r.change_pct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {h.rows.length > HOLDING_ROWS && (
            <button
              type="button"
              onClick={() => setAll((v) => !v)}
              className="mt-2 text-sm text-accent hover:underline"
            >
              {all ? 'Show top ' + HOLDING_ROWS : `Show all ${h.rows.length}`}
            </button>
          )}
        </>
      )}
    </Card>
  )
}

function Ticket({
  d,
  amount,
  onAmount,
}: {
  d: Detail
  amount: number
  onAmount: (v: number) => void
}) {
  const t = d.ticket
  return (
    <Card
      title="Trade ticket"
      action={
        <label className="flex items-center gap-2 text-sm text-ink-2">
          Amount ₹
          <input
            type="number"
            min={1}
            step={1000}
            defaultValue={amount}
            onBlur={(e) => {
              const v = Number(e.target.value)
              if (v > 0) onAmount(v)
            }}
            className={`${INPUT} num w-32 py-1.5`}
          />
        </label>
      }
    >
      {t.price_source === 'NONE' ? (
        <Empty>No price available (no live quote and no stored bars), so nothing to size.</Empty>
      ) : (
        <>
          <StatGrid>
            <Stat
              label={t.price_source === 'LIVE' ? 'Price (live)' : 'Price (last close)'}
              value={inr(t.price)}
            />
            <Stat label="Units you can buy" value={num(t.units)} />
            <Stat label="Order value" value={inr(t.value)} />
            <Stat label="Buy charges" value={inr(t.buy_charges)} />
            <Stat label="Sell charges" value={inr(t.sell_charges)} />
            <Stat label="Round-trip charges" value={pct(t.round_trip_pct)} />
            <Stat label="Break-even rise" value={pct(t.breakeven_pct)} />
          </StatGrid>
          <p className="mt-2 text-xs text-ink-3">
            Whole units in multiples of the market lot, Zerodha delivery charges from the rates file
            {t.rates_effective ? ` effective ${istDate(t.rates_effective)}` : ''}. Slippage and the
            bid-ask spread are not included. Informational only: this page places no orders.
          </p>
        </>
      )}
    </Card>
  )
}

export default function EtfDetail() {
  const etfs = useEtfs()
  const [params, setParams] = useSearchParams()
  const symbol = (params.get('symbol') ?? '').toUpperCase()
  const [amount, setAmount] = useState(DEFAULT_AMOUNT)
  const [filter, setFilter] = useState('')
  const [tab, setTab] = useState<Tab>('Detail')
  const detail = useEtfDetail(symbol, amount)

  const options = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return (etfs.data ?? []).filter(
      (e) => e.symbol === symbol || `${e.symbol} ${e.name}`.toLowerCase().includes(q),
    )
  }, [etfs.data, filter, symbol])

  return (
    <div className="space-y-4">
      <div className={PILL_GROUP} role="group" aria-label="View">
        {TABS.map((t) => (
          <button key={t} type="button" onClick={() => setTab(t)} className={pill(tab === t)}>
            {t}
          </button>
        ))}
      </div>

      {/* Both tabs stay mounted so switching keeps the selection and the loaded data. */}
      <div className={tab === 'Detail' ? 'space-y-4' : 'hidden'}>
        <Card>
          <div className="flex flex-wrap items-center gap-3">
            <input
              type="search"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="Filter ETFs…"
              aria-label="Filter ETFs"
              className={`${INPUT} w-48 py-1.5`}
            />
            <select
              aria-label="ETF"
              value={symbol}
              onChange={(e) => setParams(e.target.value ? { symbol: e.target.value } : {})}
              className={`${INPUT} min-w-64`}
            >
              <option value="">Select an ETF…</option>
              {options.map((e) => (
                <option key={e.symbol} value={e.symbol}>
                  {e.symbol} · {e.name}
                </option>
              ))}
            </select>
            {etfs.data && (
              <span className="text-xs text-ink-3">
                {options.length} of {etfs.data.length} ETFs
              </span>
            )}
          </div>
          {etfs.error != null && <ErrorBox error={etfs.error} />}
        </Card>

        {symbol === '' && <Empty>Select an ETF to see its holdings, NAV and trade numbers.</Empty>}
        {symbol !== '' && detail.isLoading && <Loading />}
        {symbol !== '' && detail.error != null && <ErrorBox error={detail.error} />}
        {detail.data && symbol !== '' && (
          <>
            <Header d={detail.data} />
            <Pricing d={detail.data} />
            <Holdings key={symbol} d={detail.data} />
            <Liquidity d={detail.data} />
            <Ticket d={detail.data} amount={amount} onAmount={setAmount} />
          </>
        )}
      </div>

      <div className={tab === 'Screener' ? '' : 'hidden'}>
        <EtfScreener
          onOpen={(s) => {
            setParams({ symbol: s })
            setTab('Detail')
          }}
        />
      </div>
    </div>
  )
}
