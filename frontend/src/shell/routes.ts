/**
 * Every page in the app, grouped the way the sidebar shows them.
 *
 * Rules: a new page adds one entry here (group, sidebar `name`, `scope` line saying what it
 * runs on, page `title` and `blurb`) plus its element in `Shell.tsx`. Pages never draw their
 * own title or links to other pages: the shell does. Routes with `nav: false` (detail pages)
 * get a breadcrumb but no sidebar entry.
 */
import { matchPath } from 'react-router'
import { STRATEGY_PAGES } from './strategyPages'

export type GroupId = 'lab' | 'backtests' | 'strategies' | 'alerts' | 'library'

export interface Route {
  id: string
  path: string
  group: GroupId
  /** Sidebar label. */
  name: string
  /** Second line in the sidebar: what it runs on. */
  scope: string
  /** Page heading. */
  title: string
  blurb: string
  /** Shown in the sidebar (default true). */
  nav?: boolean
}

export const GROUPS: { id: GroupId; name: string }[] = [
  { id: 'lab', name: 'Lab' },
  { id: 'backtests', name: 'Backtests' },
  { id: 'strategies', name: 'Strategies' },
  { id: 'alerts', name: 'Alerts' },
  { id: 'library', name: 'Library' },
]

export const ROUTES: Route[] = [
  {
    id: 'overview',
    path: '/',
    group: 'lab',
    name: 'Overview',
    scope: 'API health · latest runs',
    title: 'Overview',
    blurb: 'Backtests of NSE, BSE and NFO strategies on Zerodha Kite data, with Zerodha charges.',
  },
  {
    id: 'runs',
    path: '/runs',
    group: 'backtests',
    name: 'Runs',
    scope: 'Every stored backtest',
    title: 'Runs',
    blurb: 'Every stored backtest run, newest first. Open one for its metrics, equity and trades.',
  },
  {
    id: 'etf-trend-plan',
    path: '/etf-trend-plan',
    group: 'backtests',
    name: 'ETF Trend Plan',
    scope: 'All ETFs · one fund',
    title: 'ETF Trend Plan',
    blurb:
      'EMA 9/26 cross with RSI(14) and the Nifty above its SMA, traded on every ETF from one fund: income by month and year, and every signal taken or missed.',
  },
  {
    id: 'stock-trend-plan',
    path: '/stock-trend-plan',
    group: 'backtests',
    name: 'Stock Trend Plan',
    scope: 'NIFTY 500 · by sector',
    title: 'Stock Trend Plan',
    blurb:
      'The ETF trend plan strategy on the NIFTY 500 stocks with the Nifty 50 above its SMA: which sectors it works in, income by month and year, and every signal taken or missed.',
  },
  {
    id: 'ema-vp-cross',
    path: '/ema-vp-cross',
    group: 'backtests',
    name: 'EMA Cross + Volume',
    scope: 'One stock or ETF',
    title: 'EMA Cross + Volume',
    blurb:
      "EMA 9/26 cross up out of a high-volume level: last month's Volume Profile value area, heavy volume and a bullish RSI divergence just before the cross. Every cross with each check, the trades and the fund, for any stock or ETF.",
  },
  {
    id: 'watch-alerts',
    path: '/watch-alerts',
    group: 'alerts',
    name: 'Watch alerts',
    scope: 'Live quotes · Telegram',
    title: 'Watch alerts',
    blurb:
      'Choose what to watch for each strategy. The scheduler keeps fetching quotes, runs the strategy on your choices and messages you on Telegram when one triggers.',
  },
  {
    id: 'etf-detail',
    path: '/etf-detail',
    group: 'library',
    name: 'ETF Detail',
    scope: 'One ETF · NAV · holdings',
    title: 'ETF Detail',
    blurb:
      'Pick an ETF to see what it holds, its price against NAV, liquidity and what a trade would cost.',
  },
  {
    id: 'volume-profile',
    path: '/volume-profile',
    group: 'library',
    name: 'Volume Profile',
    scope: 'One symbol · POC · value area',
    title: 'Volume Profile',
    blurb:
      'At which prices a stock traded the most volume each day, week or month: the point of control (POC) and the value area around it, built from the finest stored bars.',
  },
  {
    id: 'run',
    path: '/runs/:runId',
    group: 'backtests',
    name: 'Run',
    scope: '',
    title: 'Backtest run',
    blurb: 'Metrics, equity, drawdown and trades of one stored run.',
    nav: false,
  },
  {
    id: 'plugins',
    path: '/plugins',
    group: 'library',
    name: 'Plugins',
    scope: 'Strategies · indicators · patterns',
    title: 'Plugins',
    blurb: 'Registered strategies, indicators and patterns, with the parameters each one takes.',
  },
]

/** One route per strategy page: `/strategy/<strategy name>`, id `strategy:<name>`. */
export const STRATEGY_ROUTES: Route[] = STRATEGY_PAGES.map((s) => ({
  id: `strategy:${s.id}`,
  path: `/strategy/${s.id}`,
  group: 'strategies',
  name: s.name,
  scope: s.universe === 'etf' ? 'ETFs · last run saved' : 'NIFTY 500 · last run saved',
  title: s.name,
  blurb: `${s.blurb} Pick the ETFs or stocks, period and parameters; the last run is saved and opens with the page.`,
}))
ROUTES.push(...STRATEGY_ROUTES)

export const NOT_FOUND: Route = {
  id: 'not-found',
  path: '*',
  group: 'lab',
  name: 'Not found',
  scope: '',
  title: 'Page not found',
  blurb: 'There is no page at this address.',
  nav: false,
}

export function routeFor(pathname: string): Route {
  return ROUTES.find((r) => matchPath({ path: r.path, end: true }, pathname)) ?? NOT_FOUND
}

export const navRoutes = (group: GroupId): Route[] =>
  ROUTES.filter((r) => r.group === group && r.nav !== false)
