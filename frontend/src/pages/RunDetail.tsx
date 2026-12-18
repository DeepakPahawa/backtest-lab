import { useParams } from 'react-router'
import {
  Area,
  AreaChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { useEquity, useRun, useTrades } from '../api/hooks'
import type { Trade } from '../api/types'
import { CHART, TABLE, TABLE_WRAP, TD, TD_NUM, TH, THEAD, TH_NUM } from '../components/styles'
import { Card, Empty, ErrorBox, Loading, Stat, StatGrid } from '../components/ui'
import { inr, istDate, istDateTime, num, pct, shortId, tone } from '../lib/format'

const TRADE_ROWS = 200

/** Trade rows are coloured by outcome instead of an Outcome column; the key sits above the table. */
const OUTCOME_ROW: Record<string, string> = {
  SUCCESS: 'bg-gain-soft/70',
  FAILURE: 'bg-loss-soft/70',
  BREAKEVEN: 'bg-warn-soft/70',
}
const OUTCOME_KEY = [
  { label: 'Success', swatch: 'bg-gain-soft border-gain/40' },
  { label: 'Breakeven', swatch: 'bg-warn-soft border-warn/40' },
  { label: 'Failure', swatch: 'bg-loss-soft border-loss/40' },
]

export default function RunDetail() {
  const { runId = '' } = useParams()
  const run = useRun(runId)
  const equity = useEquity(runId)
  const trades = useTrades(runId)

  if (run.isPending) return <Loading />
  if (run.isError) return <ErrorBox error={run.error} />
  const r = run.data
  const o = r.overall ?? {}
  const points = equity.data?.points ?? []

  return (
    <div className="space-y-4">
      <Card>
        <div className="text-lg font-semibold text-ink">
          {r.strategy} <span className="font-normal text-ink-3">v{r.strategy_version}</span> ·{' '}
          <span className="font-mono text-ink-2">{shortId(r.id)}</span>
        </div>
        <p className="mt-1 text-sm text-ink-2">
          {r.timeframe} bars, {istDate(r.start_date)} → {istDate(r.end_date)}, starting capital{' '}
          {inr(r.initial_capital)},{' '}
          {r.universe?.name ?? `${r.universe?.symbols.length ?? 0} symbols`}. Signals on a bar's
          close fill at the next bar's open; Zerodha charges included.
        </p>
      </Card>

      <StatGrid>
        <Stat label="Net P&L" value={inr(o.net_pnl)} className={tone(o.net_pnl)} />
        <Stat
          label="Total return"
          value={pct(o.total_return_pct)}
          className={tone(o.total_return_pct)}
        />
        <Stat label="CAGR" value={pct(o.cagr_pct)} className={tone(o.cagr_pct)} />
        <Stat label="Worst drawdown" value={pct(o.max_drawdown_pct)} />
        <Stat label="Trades" value={num(o.trades)} />
        <Stat label="Success rate" value={pct(o.success_rate)} />
        <Stat label="Profit factor" value={num(o.profit_factor)} />
        <Stat label="Sharpe" value={num(o.sharpe)} />
      </StatGrid>

      <Card title="Equity">
        {equity.isPending ? (
          <Loading />
        ) : equity.isError ? (
          <ErrorBox error={equity.error} />
        ) : points.length === 0 ? (
          <Empty>No equity curve stored for this run.</Empty>
        ) : (
          <>
            <ResponsiveContainer width="100%" height={280}>
              <LineChart data={points} margin={{ top: 8, right: 16, bottom: 0, left: 8 }}>
                <CartesianGrid stroke={CHART.grid} vertical={false} />
                <XAxis
                  dataKey="time"
                  tickFormatter={istDate}
                  minTickGap={60}
                  stroke={CHART.axis}
                  tick={CHART.tick}
                />
                <YAxis
                  tickFormatter={(v: number) => inr(v)}
                  width={104}
                  stroke={CHART.axis}
                  tick={CHART.tick}
                  domain={['auto', 'auto']}
                />
                <Tooltip
                  labelFormatter={(l) => istDateTime(String(l))}
                  formatter={(v) => [inr(Number(v)), 'Equity']}
                />
                <Line
                  type="monotone"
                  dataKey="equity"
                  stroke={CHART.line}
                  dot={false}
                  strokeWidth={2}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
            <h3 className="mt-3 mb-1 text-xs text-ink-3">Drawdown</h3>
            <ResponsiveContainer width="100%" height={120}>
              <AreaChart data={points} margin={{ top: 0, right: 16, bottom: 0, left: 8 }}>
                <CartesianGrid stroke={CHART.grid} vertical={false} />
                <XAxis dataKey="time" hide />
                <YAxis
                  tickFormatter={(v: number) => `${v}%`}
                  width={104}
                  stroke={CHART.axis}
                  tick={CHART.tick}
                />
                <Tooltip
                  labelFormatter={(l) => istDateTime(String(l))}
                  formatter={(v) => [pct(Number(v)), 'Drawdown']}
                />
                <Area
                  dataKey="drawdown_pct"
                  stroke={CHART.loss}
                  fill={CHART.lossSoft}
                  isAnimationActive={false}
                />
              </AreaChart>
            </ResponsiveContainer>
          </>
        )}
      </Card>

      <Card title="Trade ledger">
        {trades.isPending ? (
          <Loading />
        ) : trades.isError ? (
          <ErrorBox error={trades.error} />
        ) : trades.data.length === 0 ? (
          <Empty>No trades.</Empty>
        ) : (
          <TradeLedger trades={trades.data} />
        )}
      </Card>
    </div>
  )
}

function TradeLedger({ trades }: { trades: Trade[] }) {
  const shown = trades.slice(0, TRADE_ROWS)
  return (
    <>
      <div className="mb-2 flex flex-wrap items-center gap-4 text-xs text-ink-3">
        {OUTCOME_KEY.map((k) => (
          <span key={k.label} className="flex items-center gap-1.5">
            <span className={`inline-block h-3 w-3 rounded-sm border ${k.swatch}`} aria-hidden />
            {k.label}
          </span>
        ))}
        {trades.length > TRADE_ROWS && (
          <span>
            Showing the first {TRADE_ROWS} of {trades.length} trades.
          </span>
        )}
      </div>
      <div className={TABLE_WRAP}>
        <table className={TABLE}>
          <thead className={THEAD}>
            <tr>
              <th className={TH_NUM}>#</th>
              <th className={TH}>Symbol</th>
              <th className={TH}>Side</th>
              <th className={TH}>Buy date (IST)</th>
              <th className={TH_NUM}>Buy price</th>
              <th className={TH}>Sell date (IST)</th>
              <th className={TH_NUM}>Sell price</th>
              <th className={TH_NUM}>Qty</th>
              <th className={TH_NUM}>Return</th>
              <th className={TH_NUM}>Profit / loss</th>
              <th className={TH}>Exit condition</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((t, i) => (
              <tr
                key={t.trade_id}
                className={`border-t border-line ${OUTCOME_ROW[t.outcome ?? ''] ?? 'bg-surface'}`}
                title={t.outcome ?? undefined}
              >
                <td className={`${TD_NUM} text-ink-3`}>{i + 1}</td>
                <td className={`${TD} font-medium`}>{t.symbol}</td>
                <td className={TD}>{t.side}</td>
                <td className={`${TD} num`}>{istDateTime(t.entry_time)}</td>
                <td className={TD_NUM}>{num(t.entry_price)}</td>
                <td className={`${TD} num`}>{istDateTime(t.exit_time)}</td>
                <td className={TD_NUM}>{num(t.exit_price)}</td>
                <td className={TD_NUM}>{num(t.quantity)}</td>
                <td className={`${TD_NUM} ${tone(t.return_pct)}`}>{pct(t.return_pct)}</td>
                <td className={`${TD_NUM} ${tone(t.net_pnl)}`}>{inr(t.net_pnl)}</td>
                <td className={TD}>{t.exit_reason ?? '–'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}
