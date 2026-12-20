/** TanStack Query hooks: one per read the pages need. Query keys start with the route. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from './client'
import type {
  AlertSelection,
  Equity,
  EmaVpCrossRequest,
  EmaVpCrossResult,
  EmaVpSymbol,
  EtfDetail,
  EtfInfo,
  EtfScreener,
  Health,
  PluginInfo,
  RunDetail,
  RunRow,
  ScanSummary,
  Trade,
  StockInfo,
  StockTrendPlanRequest,
  StockTrendPlanResult,
  TrendOptionsInfo,
  TrendPlanRequest,
  TrendPlanResult,
  VolumeProfileQuery,
  VolumeProfileResult,
  VolumeSymbol,
} from './types'

export const useHealth = () =>
  useQuery({
    queryKey: ['health'],
    queryFn: async () => (await unwrap(api.GET('/health'))) as unknown as Health,
  })

export const useRuns = (strategy?: string) =>
  useQuery({
    queryKey: ['backtests', { strategy }],
    queryFn: async () =>
      (await unwrap(
        api.GET('/backtests', { params: { query: { strategy: strategy || null, limit: 200 } } }),
      )) as unknown as RunRow[],
  })

export const useRun = (runId: string) =>
  useQuery({
    queryKey: ['backtests', runId],
    queryFn: async () =>
      (await unwrap(
        api.GET('/backtests/{run_id}', { params: { path: { run_id: runId } } }),
      )) as unknown as RunDetail,
  })

export const useEquity = (runId: string) =>
  useQuery({
    queryKey: ['backtests', runId, 'equity'],
    queryFn: async () =>
      (await unwrap(
        api.GET('/backtests/{run_id}/equity', { params: { path: { run_id: runId } } }),
      )) as unknown as Equity,
  })

export const useTrades = (runId: string) =>
  useQuery({
    queryKey: ['backtests', runId, 'trades'],
    queryFn: async () =>
      (await unwrap(
        api.GET('/backtests/{run_id}/trades', { params: { path: { run_id: runId } } }),
      )) as unknown as Trade[],
  })

export const usePlugins = (kind?: string) =>
  useQuery({
    queryKey: ['plugins', kind ?? 'main'],
    queryFn: async () =>
      (await unwrap(
        api.GET('/plugins', { params: { query: { kind: kind ?? null } } }),
      )) as unknown as Record<string, PluginInfo[]>,
  })

/** Runs the ETF trend plan simulation (a POST that returns the whole result). */
export const useTrendPlan = () =>
  useMutation({
    mutationFn: async (body: TrendPlanRequest) =>
      (await unwrap(api.POST('/etf-trend-plan', { body }))) as unknown as TrendPlanResult,
  })

export const useEtfs = () =>
  useQuery({
    queryKey: ['etf-trend-plan', 'etfs'],
    queryFn: async () => (await unwrap(api.GET('/etf-trend-plan/etfs'))) as unknown as EtfInfo[],
  })

/** The ETFs the daily Telegram alerts watch, and whether the alert job is switched on. */
export const useAlertSelection = () =>
  useQuery({
    queryKey: ['etf-trend-plan', 'alerts'],
    queryFn: async () =>
      (await unwrap(api.GET('/etf-trend-plan/alerts'))) as unknown as AlertSelection,
  })

export const useSaveAlertSelection = () => {
  const client = useQueryClient()
  return useMutation({
    mutationFn: async (symbols: string[]) =>
      (await unwrap(
        api.PUT('/etf-trend-plan/alerts', { body: { symbols } }),
      )) as unknown as AlertSelection,
    onSuccess: (data) => client.setQueryData(['etf-trend-plan', 'alerts'], data),
  })
}

/** Scan the watched ETFs now (needs today's Kite login; sends no Telegram message). */
export const useScanAlerts = () => {
  const client = useQueryClient()
  return useMutation({
    mutationFn: async () =>
      (await unwrap(api.POST('/etf-trend-plan/alerts/scan'))) as unknown as ScanSummary,
    onSuccess: () => client.invalidateQueries({ queryKey: ['etf-trend-plan', 'alerts'] }),
  })
}

/** One ETF's profile, NAV, holdings and trade ticket; `amount` sizes the ticket. */
export const useEtfDetail = (symbol: string, amount: number) =>
  useQuery({
    queryKey: ['etf-detail', symbol, amount],
    enabled: symbol !== '' && amount > 0,
    refetchInterval: 60_000,
    queryFn: async () =>
      (await unwrap(
        api.GET('/etf-detail/{symbol}', { params: { path: { symbol }, query: { amount } } }),
      )) as unknown as EtfDetail,
  })

/** Every ETF with category, 20-day averages and today's live volume. */
export const useEtfScreener = () =>
  useQuery({
    queryKey: ['etf-detail', 'screener'],
    refetchInterval: 60_000,
    queryFn: async () => (await unwrap(api.GET('/etf-detail'))) as unknown as EtfScreener,
  })

/** Runs the trend plan on the NIFTY 500 stocks (a POST that returns the whole result). */
export const useStockTrendPlan = () =>
  useMutation({
    mutationFn: async (body: StockTrendPlanRequest) =>
      (await unwrap(api.POST('/stock-trend-plan', { body }))) as unknown as StockTrendPlanResult,
  })

export const useStocks = () =>
  useQuery({
    queryKey: ['stock-trend-plan', 'stocks'],
    queryFn: async () =>
      (await unwrap(api.GET('/stock-trend-plan/stocks'))) as unknown as StockInfo[],
  })

/** Strategies a trend-plan page can apply and the years its data covers. */
export const useTrendOptions = (page: 'etf-trend-plan' | 'stock-trend-plan') =>
  useQuery({
    queryKey: [page, 'options'],
    queryFn: async () => (await unwrap(api.GET(`/${page}/options`))) as unknown as TrendOptionsInfo,
  })

/** NSE symbols with stored daily bars, for the Volume Profile picker. */
export const useVolumeSymbols = () =>
  useQuery({
    queryKey: ['volume-profile', 'symbols'],
    staleTime: 5 * 60_000,
    queryFn: async () =>
      (await unwrap(api.GET('/volume-profile/symbols'))) as unknown as VolumeSymbol[],
  })

/** One profile per day / week / month, built on the server from stored bars. */
export const useVolumeProfile = (query: VolumeProfileQuery) =>
  useQuery({
    queryKey: ['volume-profile', query],
    enabled: query.symbol !== '',
    queryFn: async () =>
      (await unwrap(
        api.GET('/volume-profile', { params: { query } }),
      )) as unknown as VolumeProfileResult,
  })

/** NSE stocks and ETFs with stored daily bars, for the EMA Cross + Volume picker. */
export const useEmaVpSymbols = () =>
  useQuery({
    queryKey: ['ema-vp-cross', 'symbols'],
    staleTime: 5 * 60_000,
    queryFn: async () =>
      (await unwrap(api.GET('/ema-vp-cross/symbols'))) as unknown as EmaVpSymbol[],
  })

/** Backtests the EMA Cross + Volume strategy on one symbol (a POST that returns the result). */
export const useEmaVpCross = () =>
  useMutation({
    mutationFn: async (body: EmaVpCrossRequest) =>
      (await unwrap(api.POST('/ema-vp-cross', { body }))) as unknown as EmaVpCrossResult,
  })

/** What a strategy page saved: the request it ran, its result and when (services/strategy_pages). */
export interface SavedRun<Req, Res> {
  page: string
  universe: 'etf' | 'stock'
  saved_at: string
  request: Req
  result: Res
}

/** Which universe a strategy page was last run on (null: never run). */
export const useLastUniverse = (page: string) =>
  useQuery({
    queryKey: ['strategy-pages', page, 'last-universe'],
    queryFn: async () =>
      (
        (await unwrap(
          api.GET('/strategy-pages/{page}/last-universe', { params: { path: { page } } }),
        )) as unknown as { universe: 'etf' | 'stock' | null }
      ).universe,
  })

/**
 * A strategy page's last saved run plus the mutation that recalculates and saves a new one.
 * `data` is the freshest of the two: the run just made, else the saved one.
 */
export function useSavedRun<Req extends object, Res>(page: string, universe: 'etf' | 'stock') {
  const qc = useQueryClient()
  const key = ['strategy-pages', page, universe]
  const saved = useQuery({
    queryKey: key,
    enabled: page !== '',
    queryFn: async () =>
      (await unwrap(
        api.GET('/strategy-pages/{page}/{universe}', { params: { path: { page, universe } } }),
      )) as unknown as SavedRun<Req, Res> | null,
  })
  const run = useMutation({
    mutationFn: async (body: Req) => {
      const path = { page }
      const res =
        universe === 'etf'
          ? await api.POST('/strategy-pages/{page}/etf', {
              params: { path },
              body: body as unknown as TrendPlanRequest,
            })
          : await api.POST('/strategy-pages/{page}/stock', {
              params: { path },
              body: body as unknown as StockTrendPlanRequest,
            })
      return (await unwrap(Promise.resolve(res as never))) as unknown as SavedRun<Req, Res>
    },
    onSuccess: (data) => {
      qc.setQueryData(key, data)
      void qc.invalidateQueries({ queryKey: ['strategy-pages', page, 'last-universe'] })
    },
  })
  return { saved, run, current: run.data ?? saved.data ?? null }
}

/** A named, versioned snapshot of every setting of a strategy page (services/strategy_presets). */
export interface Preset<Req> {
  id: string
  name: string
  version: number
  created_at: string
  request: Req
}

/** Saved presets of a strategy page: list, save (same name = next version) and delete. */
export function usePresets<Req extends object>(page: string, universe: 'etf' | 'stock') {
  const qc = useQueryClient()
  const key = ['strategy-pages', page, universe, 'presets']
  const path = { page, universe }
  const list = useQuery({
    queryKey: key,
    queryFn: async () =>
      (await unwrap(
        api.GET('/strategy-pages/{page}/{universe}/presets', { params: { path } }),
      )) as unknown as Preset<Req>[],
  })
  const save = useMutation({
    mutationFn: async (v: { name: string; request: Req }) =>
      (await unwrap(
        api.POST('/strategy-pages/{page}/{universe}/presets', {
          params: { path },
          body: { name: v.name, request: v.request as unknown as Record<string, never> },
        }),
      )) as unknown as Preset<Req>,
    onSuccess: () => void qc.invalidateQueries({ queryKey: key }),
  })
  const remove = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        api.DELETE('/strategy-pages/{page}/{universe}/presets/{preset_id}', {
          params: { path: { ...path, preset_id: id } },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: key }),
  })
  return { list, save, remove }
}
