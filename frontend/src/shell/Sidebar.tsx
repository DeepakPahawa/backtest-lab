import { useState } from 'react'
import { Link, NavLink } from 'react-router'
import { GroupIcon } from './GroupIcon'
import { GROUPS, navRoutes, type GroupId, type Route } from './routes'
import { ThemeToggle } from './ThemeToggle'

const OPEN_KEY = 'btl-nav-groups'

function readOpen(): Record<GroupId, boolean> {
  const all = Object.fromEntries(GROUPS.map((g) => [g.id, true])) as Record<GroupId, boolean>
  try {
    const saved = JSON.parse(localStorage.getItem(OPEN_KEY) ?? 'null') as Partial<
      Record<GroupId, boolean>
    > | null
    return { ...all, ...saved }
  } catch {
    return all
  }
}

interface Props {
  route: Route
  rail: boolean
  onToggleRail?: () => void
  /** Rail mode: a group icon was clicked, so open the full sidebar. */
  onExpandGroup?: () => void
  /** Drawer mode: close button. */
  onClose?: () => void
}

const navBtn =
  'grid h-8 w-8 shrink-0 place-items-center rounded-md text-nav-ink-3 hover:bg-nav-2 hover:text-nav-ink'

export function Sidebar({ route, rail, onToggleRail, onExpandGroup, onClose }: Props) {
  const [open, setOpen] = useState(readOpen)

  const toggle = (g: GroupId) =>
    setOpen((o) => {
      const next = { ...o, [g]: !o[g] }
      try {
        localStorage.setItem(OPEN_KEY, JSON.stringify(next))
      } catch {
        /* not persisted */
      }
      return next
    })

  if (rail)
    return (
      <aside
        className="flex h-full flex-col items-center gap-1 bg-nav py-3 text-nav-ink"
        aria-label="Pages"
      >
        <button
          type="button"
          onClick={onToggleRail}
          className={`${navBtn} mb-3`}
          aria-label="Show the sidebar"
          title="Show the sidebar (⌘B)"
        >
          <svg
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            aria-hidden
          >
            <rect x="3.5" y="4.5" width="17" height="15" rx="2" />
            <path d="M9 4.5v15M13 10l2 2-2 2" />
          </svg>
        </button>
        {GROUPS.map((g) => {
          const here = route.group === g.id
          return (
            <button
              key={g.id}
              type="button"
              onClick={() => {
                if (!open[g.id]) toggle(g.id)
                onExpandGroup?.()
              }}
              title={g.name}
              aria-label={`${g.name}${here ? ' (current)' : ''}`}
              className={`relative grid h-10 w-10 place-items-center rounded-lg transition-colors ${here ? 'bg-nav-2 text-marigold' : 'text-nav-ink-2 hover:bg-nav-2 hover:text-nav-ink'}`}
            >
              {here && (
                <span
                  className="absolute top-2 bottom-2 -left-3 w-[3px] rounded-r bg-marigold"
                  aria-hidden
                />
              )}
              <GroupIcon id={g.id} />
            </button>
          )
        })}
        <div className="mt-auto">
          <ThemeToggle compact className={navBtn} />
        </div>
      </aside>
    )

  return (
    <aside className="flex h-full flex-col bg-nav text-nav-ink" aria-label="Pages">
      <div className="flex items-start justify-between gap-2 px-5 pt-5 pb-4">
        <Link to="/" className="rounded-sm">
          <div className="font-display text-[1.375rem] leading-none font-bold tracking-[-0.02em]">
            Backtest Lab
          </div>
          <div className="mt-1.5 text-[0.8125rem] text-nav-ink-3">NSE · BSE · NFO on Kite data</div>
        </Link>
        {onToggleRail && (
          <button
            type="button"
            onClick={onToggleRail}
            className={navBtn}
            aria-label="Fold the sidebar"
            title="Fold the sidebar (⌘B)"
          >
            <svg
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
              aria-hidden
            >
              <rect x="3.5" y="4.5" width="17" height="15" rx="2" />
              <path d="M9 4.5v15M15 10l-2 2 2 2" />
            </svg>
          </button>
        )}
        {onClose && (
          <button type="button" onClick={onClose} className={navBtn} aria-label="Close">
            <svg
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
              aria-hidden
            >
              <path d="M6 6l12 12M18 6 6 18" />
            </svg>
          </button>
        )}
      </div>

      <nav className="nav-scroll min-h-0 flex-1 overflow-y-auto px-3 pb-4">
        {GROUPS.map((g) => {
          const items = navRoutes(g.id)
          const here = route.group === g.id
          // The group holding the current page is always open.
          const isOpen = open[g.id] || here
          return (
            <section key={g.id} className="mt-2 first:mt-0">
              <button
                type="button"
                onClick={() => toggle(g.id)}
                aria-expanded={isOpen}
                aria-controls={`nav-${g.id}`}
                className="group flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left hover:bg-nav-2"
              >
                <span
                  className={here ? 'text-marigold' : 'text-nav-ink-3 group-hover:text-nav-ink-2'}
                >
                  <GroupIcon id={g.id} />
                </span>
                <span className="flex-1 font-display text-[0.9375rem] font-medium tracking-[-0.005em]">
                  {g.name}
                </span>
                <span className="num text-xs text-nav-ink-3">{items.length}</span>
                <svg
                  width="14"
                  height="14"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  className={`text-nav-ink-3 transition-transform duration-150 ${isOpen ? 'rotate-90' : ''}`}
                  aria-hidden
                >
                  <path d="m9 6 6 6-6 6" />
                </svg>
              </button>
              {isOpen && (
                <ul
                  id={`nav-${g.id}`}
                  className="mt-0.5 mb-1 ml-[1.15rem] space-y-px border-l border-nav-line pl-2"
                >
                  {items.map((r) => (
                    <li key={r.id}>
                      <NavLink
                        to={r.path}
                        end={r.path === '/'}
                        onClick={onClose}
                        className={({ isActive }) =>
                          `relative block rounded-md px-2.5 py-1.5 transition-colors ${isActive ? 'bg-nav-2' : 'hover:bg-nav-2/60'}`
                        }
                      >
                        {({ isActive }) => (
                          <>
                            {isActive && (
                              <span
                                className="absolute top-1.5 bottom-1.5 -left-[0.6rem] w-[3px] rounded-full bg-marigold"
                                aria-hidden
                              />
                            )}
                            <span
                              className={`block text-sm leading-snug ${isActive ? 'font-medium text-nav-ink' : 'text-nav-ink-2'}`}
                            >
                              {r.name}
                            </span>
                            <span className="block text-xs leading-snug text-nav-ink-3">
                              {r.scope}
                            </span>
                          </>
                        )}
                      </NavLink>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )
        })}
      </nav>

      <div className="flex items-center justify-between gap-2 border-t border-nav-line px-4 py-3">
        <ThemeToggle className="inline-flex h-8 items-center gap-2 rounded-md px-2 text-sm whitespace-nowrap text-nav-ink-2 hover:bg-nav-2 hover:text-nav-ink" />
        <span className="hidden text-xs text-nav-ink-3 lg:inline">⌘B folds this</span>
      </div>
    </aside>
  )
}
