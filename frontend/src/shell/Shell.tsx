/**
 * App frame: indigo sidebar (folds to an icon rail with ⌘/Ctrl+B on desktop, a drawer on small
 * screens), a breadcrumb bar, and the page title + blurb from `routes.ts` above every page.
 */
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Route as RouterRoute, Routes, useLocation } from 'react-router'
import EmaVpCross from '../pages/EmaVpCross'
import EtfDetail from '../pages/EtfDetail'
import EtfTrendPlan from '../pages/EtfTrendPlan'
import StockTrendPlan from '../pages/StockTrendPlan'
import NotFound from '../pages/NotFound'
import Overview from '../pages/Overview'
import Plugins from '../pages/Plugins'
import StrategyPage from '../pages/StrategyPage'
import RunDetail from '../pages/RunDetail'
import Runs from '../pages/Runs'
import VolumeProfile from '../pages/VolumeProfile'
import WatchAlerts from '../pages/WatchAlerts'
import { GroupIcon } from './GroupIcon'
import { GROUPS, ROUTES, routeFor, type Route } from './routes'
import { STRATEGY_PAGES } from './strategyPages'
import { Sidebar } from './Sidebar'

const RAIL_KEY = 'btl-nav-rail'

/** One element per route id in routes.ts. */
const PAGES: Record<string, ReactNode> = {
  overview: <Overview />,
  runs: <Runs />,
  run: <RunDetail />,
  plugins: <Plugins />,
  'etf-trend-plan': <EtfTrendPlan />,
  'stock-trend-plan': <StockTrendPlan />,
  'etf-detail': <EtfDetail />,
  'watch-alerts': <WatchAlerts />,
  'volume-profile': <VolumeProfile />,
  'ema-vp-cross': <EmaVpCross />,
  ...Object.fromEntries(
    STRATEGY_PAGES.map((s) => [
      `strategy:${s.id}`,
      <StrategyPage key={s.id} page={s.id} defaultUniverse={s.universe} />,
    ]),
  ),
}

function readRail(): boolean {
  try {
    return localStorage.getItem(RAIL_KEY) === '1'
  } catch {
    return false
  }
}

export default function Shell() {
  const { pathname } = useLocation()
  const route = routeFor(pathname)
  const group = GROUPS.find((g) => g.id === route.group) ?? GROUPS[0]
  const [rail, setRail] = useState(readRail)
  const [drawer, setDrawer] = useState(false)

  useEffect(() => {
    document.title = `${route.title} · Backtest Lab`
  }, [route])

  const toggleRail = useCallback(() => {
    setRail((r) => {
      try {
        localStorage.setItem(RAIL_KEY, r ? '0' : '1')
      } catch {
        /* not persisted */
      }
      return !r
    })
  }, [])

  // Cmd/Ctrl+B hides the sidebar (rail on desktop, drawer on small screens); Esc closes the drawer.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'b') {
        e.preventDefault()
        if (window.matchMedia('(min-width: 1024px)').matches) toggleRail()
        else setDrawer((d) => !d)
      } else if (e.key === 'Escape') setDrawer(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [toggleRail])

  return (
    <div className="flex h-full bg-bg text-ink">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-[60] focus:rounded-md focus:bg-surface focus:px-3 focus:py-2"
      >
        Skip to content
      </a>

      {/* Desktop: a fixed column that folds to an icon rail. */}
      <div
        className={`hidden shrink-0 transition-[width] duration-200 lg:block ${rail ? 'w-16' : 'w-[18.5rem]'}`}
      >
        <Sidebar
          route={route}
          rail={rail}
          onToggleRail={toggleRail}
          onExpandGroup={() => rail && toggleRail()}
        />
      </div>

      {/* Small screens: the same sidebar as a drawer. */}
      <div
        className={`fixed inset-0 z-50 lg:hidden ${drawer ? '' : 'pointer-events-none'}`}
        aria-hidden={!drawer}
      >
        <div
          className={`absolute inset-0 bg-[#0b0e1f]/50 transition-opacity ${drawer ? 'opacity-100' : 'opacity-0'}`}
          onClick={() => setDrawer(false)}
        />
        <div
          className={`absolute inset-y-0 left-0 w-[min(19rem,86vw)] shadow-2xl transition-transform duration-200 ${drawer ? 'translate-x-0' : '-translate-x-full'}`}
        >
          {drawer && <Sidebar route={route} rail={false} onClose={() => setDrawer(false)} />}
        </div>
      </div>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-3 border-b border-line bg-surface px-3 sm:px-5">
          <button
            type="button"
            onClick={() => setDrawer(true)}
            aria-label="Open pages"
            className="grid h-8 w-8 place-items-center rounded-md text-ink-2 hover:bg-surface-2 lg:hidden"
          >
            <svg
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              aria-hidden
            >
              <path d="M4 7h16M4 12h16M4 17h10" />
            </svg>
          </button>
          <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-2 text-sm">
            <span className="hidden items-center gap-1.5 text-ink-3 sm:flex">
              <span className="text-ink-4">
                <GroupIcon id={group.id} size={15} />
              </span>
              {group.name}
            </span>
            <span className="hidden text-ink-4 sm:inline" aria-hidden>
              /
            </span>
            <span className="truncate font-medium text-ink" aria-current="page">
              {route.name}
            </span>
          </nav>
        </header>

        <main id="main" className="min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto w-full max-w-[1500px] px-4 py-5 sm:px-6">
            <PageHeader route={route} />
            <Routes>
              {ROUTES.map((r) => (
                <RouterRoute key={r.id} path={r.path} element={PAGES[r.id] ?? <NotFound />} />
              ))}
              <RouterRoute path="*" element={<NotFound />} />
            </Routes>
          </div>
        </main>
      </div>
    </div>
  )
}

function PageHeader({ route }: { route: Route }) {
  return (
    <div className="mb-5">
      <h1 className="font-display text-[1.5rem] leading-tight font-bold tracking-[-0.015em] text-ink sm:text-[1.75rem]">
        {route.title}
      </h1>
      <p className="mt-1 max-w-[72ch] text-[0.9375rem] leading-relaxed text-ink-2">{route.blurb}</p>
    </div>
  )
}
