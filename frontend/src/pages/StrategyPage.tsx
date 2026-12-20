import { useCallback, useState } from 'react'
import { useLastUniverse } from '../api/hooks'
import type { StockTrendPlanRequest, TrendPlanRequest } from '../api/types'
import { PresetBar } from '../components/PresetBar'
import { PILL_GROUP, pill } from '../components/styles'
import { Loading } from '../components/ui'
import EtfTrendPlan from './EtfTrendPlan'
import StockTrendPlan from './StockTrendPlan'

type Universe = 'etf' | 'stock'
const UNIVERSES: { id: Universe; label: string }[] = [
  { id: 'etf', label: 'ETFs' },
  { id: 'stock', label: 'NIFTY 500 stocks' },
]

/**
 * One page per strategy: the strategy is fixed, everything else (parameters, period, instruments,
 * fund rules) is yours. The last run of each universe is saved by the server and shown on open;
 * the page opens on the universe you used last. All numbers come from the API.
 */
export default function StrategyPage({
  page,
  defaultUniverse,
}: {
  page: string
  defaultUniverse: Universe
}) {
  const last = useLastUniverse(page)
  const [picked, setPicked] = useState<Universe | null>(null)
  // The settings the plan below would send right now, and a preset the user just picked.
  const [current, setCurrent] = useState<TrendPlanRequest | StockTrendPlanRequest | null>(null)
  const [applied, setApplied] = useState<{
    request: TrendPlanRequest | StockTrendPlanRequest
    nonce: number
  } | null>(null)
  const onRequest = useCallback((r: TrendPlanRequest | StockTrendPlanRequest) => setCurrent(r), [])
  if (last.isPending) return <Loading />
  const universe = picked ?? last.data ?? defaultUniverse
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start gap-3">
        <div className={PILL_GROUP} role="group" aria-label="Run on">
          {UNIVERSES.map((u) => (
            <button
              key={u.id}
              type="button"
              className={pill(universe === u.id)}
              aria-pressed={universe === u.id}
              onClick={() => {
                setPicked(u.id)
                setCurrent(null)
                setApplied(null)
              }}
            >
              {u.label}
            </button>
          ))}
        </div>
        <PresetBar
          key={`${page}:${universe}`}
          page={page}
          universe={universe}
          current={current}
          onApply={(request) => setApplied((a) => ({ request, nonce: (a?.nonce ?? 0) + 1 }))}
        />
      </div>
      {/* keyed so each universe restores its own saved run */}
      {universe === 'etf' ? (
        <EtfTrendPlan
          key={`${page}:etf`}
          pin={{ page, applied: applied as never, onRequest: onRequest as never }}
        />
      ) : (
        <StockTrendPlan
          key={`${page}:stock`}
          pin={{ page, applied: applied as never, onRequest: onRequest as never }}
        />
      )}
    </div>
  )
}
