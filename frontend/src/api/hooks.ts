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
