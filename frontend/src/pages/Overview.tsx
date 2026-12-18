import { Link } from 'react-router'
import { useHealth, useRuns } from '../api/hooks'
import { TABLE, TABLE_WRAP, TD, TH, THEAD, TR, badge } from '../components/styles'
import { Card, Empty, ErrorBox, Loading, Stat } from '../components/ui'
import { istDateTime, shortId } from '../lib/format'

const LATEST = 5

export default function Overview() {
  const health = useHealth()
  const runs = useRuns()

  return (
    <div className="space-y-4">
      {health.isPending ? (
        <Loading />
      ) : health.isError ? (
        <ErrorBox error={health.error} />
      ) : (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Stat
            label="API"
            value={health.data.status === 'ok' ? 'Online' : health.data.status}
            className={health.data.status === 'ok' ? 'text-gain' : 'text-loss'}
          />
          <Stat label="Version" value={health.data.version} />
          <Stat label="Job mode" value={health.data.job_mode} />
          <Stat label="Stored runs" value={runs.data ? String(runs.data.length) : '…'} />
        </div>
      )}

      <Card
        title="Latest runs"
        action={
          <Link to="/runs" className="text-sm text-accent hover:underline">
            All runs →
          </Link>
        }
      >
        {runs.isPending ? (
          <Loading />
        ) : runs.isError ? (
          <ErrorBox error={runs.error} />
        ) : runs.data.length === 0 ? (
          <Empty>
            No runs yet. Load demo data with <code>uv run backtestlab sample load</code>, then run{' '}
            <code>uv run backtestlab backtest run sma_crossover TCS</code>.
          </Empty>
        ) : (
          <div className={TABLE_WRAP}>
            <table className={TABLE}>
              <thead className={THEAD}>
                <tr>
                  <th className={TH}>Run</th>
                  <th className={TH}>Strategy</th>
                  <th className={TH}>Timeframe</th>
                  <th className={TH}>Status</th>
                  <th className={TH}>Started (IST)</th>
                </tr>
              </thead>
              <tbody>
                {runs.data.slice(0, LATEST).map((r) => (
                  <tr key={r.id} className={TR}>
                    <td className={TD}>
                      <Link to={`/runs/${r.id}`} className="font-mono text-accent hover:underline">
                        {shortId(r.id)}
                      </Link>
                    </td>
                    <td className={TD}>{r.strategy}</td>
                    <td className={TD}>{r.timeframe}</td>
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
      </Card>
    </div>
  )
}
