import { useState } from 'react'
import { Link } from 'react-router'
import { useRuns } from '../api/hooks'
import {
  INPUT,
  TABLE,
  TABLE_WRAP,
  TD,
  TD_NUM,
  TH,
  THEAD,
  TH_NUM,
  TR,
  badge,
} from '../components/styles'
import { Empty, ErrorBox, Loading } from '../components/ui'
import { inr, istDate, istDateTime, shortId } from '../lib/format'

export default function Runs() {
  const [strategy, setStrategy] = useState('')
  const runs = useRuns(strategy.trim() || undefined)

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <input
          aria-label="Filter by strategy"
          placeholder="Filter by strategy name…"
          value={strategy}
          onChange={(e) => setStrategy(e.target.value)}
          className={`${INPUT} w-72`}
        />
        {runs.data && (
          <span className="text-ink-3">
            {runs.data.length} {runs.data.length === 1 ? 'run' : 'runs'}
          </span>
        )}
      </div>
      {runs.isPending ? (
        <Loading />
      ) : runs.isError ? (
        <ErrorBox error={runs.error} />
      ) : runs.data.length === 0 ? (
        <Empty>No runs match.</Empty>
      ) : (
        <div className={TABLE_WRAP}>
          <table className={TABLE}>
            <thead className={THEAD}>
              <tr>
                <th className={TH}>Run</th>
                <th className={TH}>Strategy</th>
                <th className={TH}>Timeframe</th>
                <th className={TH}>Universe</th>
                <th className={TH}>Period</th>
                <th className={TH_NUM}>Capital</th>
                <th className={TH}>Status</th>
                <th className={TH}>Started (IST)</th>
              </tr>
            </thead>
            <tbody className="bg-surface">
              {runs.data.map((r) => (
                <tr key={r.id} className={TR}>
                  <td className={TD}>
                    <Link to={`/runs/${r.id}`} className="font-mono text-accent hover:underline">
                      {shortId(r.id)}
                    </Link>
                  </td>
                  <td className={TD}>
                    {r.strategy} <span className="text-ink-4">v{r.strategy_version}</span>
                  </td>
                  <td className={TD}>{r.timeframe}</td>
                  <td className={TD}>
                    {r.universe?.name ?? `${r.universe?.symbols.length ?? 0} symbols`}
                  </td>
                  <td className={`${TD} num`}>
                    {istDate(r.start_date)} → {istDate(r.end_date)}
                  </td>
                  <td className={TD_NUM}>{inr(r.initial_capital)}</td>
                  <td className={TD}>
                    <span className={badge(r.status)}>{r.status}</span>
                  </td>
                  <td className={`${TD} num`}>{istDateTime(r.started_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
