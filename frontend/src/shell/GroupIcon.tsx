import type { GroupId } from './routes'

/** One glyph per sidebar group: a pulse for the lab, a rising line for backtests, a bell for alerts, stacked layers for the plugin library. */
export function GroupIcon({ id, size = 18 }: { id: GroupId; size?: number }) {
  const p = {
    width: size,
    height: size,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.8,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    'aria-hidden': true,
  }
  if (id === 'lab')
    return (
      <svg {...p}>
        <path d="M3 12h4l2.5-6 5 12 2.5-6h4" />
      </svg>
    )
  if (id === 'strategies')
    return (
      <svg {...p}>
        <rect x="4" y="4" width="7" height="7" rx="1.5" />
        <rect x="13" y="4" width="7" height="7" rx="1.5" />
        <rect x="4" y="13" width="7" height="7" rx="1.5" />
        <rect x="13" y="13" width="7" height="7" rx="1.5" />
      </svg>
    )
  if (id === 'alerts')
    return (
      <svg {...p}>
        <path d="M6 9a6 6 0 1 1 12 0c0 6 2.5 7.5 2.5 7.5h-17S6 15 6 9Z" />
        <path d="M10 20a2 2 0 0 0 4 0" />
      </svg>
    )
  if (id === 'library')
    return (
      <svg {...p}>
        <path d="M12 3 3 7.5l9 4.5 9-4.5L12 3Z" />
        <path d="m3 12 9 4.5 9-4.5" />
        <path d="m3 16.5 9 4.5 9-4.5" />
      </svg>
    )
  return (
    <svg {...p}>
      <path d="M4 18 10 12l4 4 6-8" />
      <path d="M15 8h5v5" />
    </svg>
  )
}
