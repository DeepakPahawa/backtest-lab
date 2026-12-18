import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import VolumeProfile from './VolumeProfile'

const queries: Record<string, unknown>[] = []

const profile = (start: string, poc: number | null, complete = true) => ({
  start,
  end: start,
  complete,
  source: poc == null ? '1D' : '5min',
  bars: poc == null ? 1 : 75,
  open: 100,
  high: 104,
  low: 98,
  close: 102,
  volume: 1000,
  poc,
  vah: poc == null ? null : poc + 1,
  val: poc == null ? null : poc - 1,
  rows:
    poc == null
      ? []
      : [
          { low: 98, high: 100, volume: 200, in_value_area: false },
          { low: 100, high: 102, volume: 600, in_value_area: true },
          { low: 102, high: 104, volume: 200, in_value_area: true },
        ],
})

let result: Record<string, unknown>

vi.mock('../api/hooks', () => ({
  useVolumeSymbols: () => ({
    data: [
      {
        symbol: 'RELIANCE',
        first: '2000-01-03',
        last: '2026-12-04',
        has_5min: true,
        has_1h: false,
      },
    ],
  }),
  useVolumeProfile: (q: Record<string, unknown>) => {
    queries.push(q)
    return { data: q.symbol ? result : undefined, isLoading: false, error: null }
  },
}))

const page = (url: string) =>
  render(
    <MemoryRouter initialEntries={[url]}>
      <VolumeProfile />
    </MemoryRouter>,
  )

describe('VolumeProfile', () => {
  beforeEach(() => {
    queries.length = 0
    result = {
      symbol: 'RELIANCE',
      period: 'day',
      rows: 40,
      value_area_pct: 70,
      profiles: [profile('2023-06-29', 101.25), profile('2023-06-30', null, false)],
      daily: [
        { date: '2023-06-29', open: 100, high: 104, low: 98, close: 102, volume: 1000 },
        { date: '2023-06-30', open: 100, high: 104, low: 98, close: 103.5, volume: 1000 },
      ],
      levels: {
        period_start: '2023-06-29',
        period_end: '2023-06-29',
        poc: 101.25,
        vah: 102.25,
        val: 100.25,
        last_close: 103.5,
        last_date: '2023-06-30',
        last_is_close: true,
        close_vs_poc_pct: 2.22,
        position: 'above value area',
      },
    }
  })

  it('asks nothing until a symbol is picked', () => {
    page('/volume-profile')
    expect(screen.getByText(/Pick a symbol/)).toBeTruthy()
  })

  it('shows the server levels and flags a day with no intraday bars', () => {
    page('/volume-profile?symbol=RELIANCE')
    expect(screen.getByText('₹101.25')).toBeTruthy()
    expect(screen.getByText('above value area')).toBeTruthy()
    expect(screen.getByText('in progress')).toBeTruthy()
    // Newest period is selected by default: it has no profile.
    expect(screen.getByText(/only one daily bar is stored/)).toBeTruthy()
  })

  it('sends the chosen period, rows and value area to the API', () => {
    page('/volume-profile?symbol=RELIANCE')
    fireEvent.click(screen.getByRole('button', { name: 'week' }))
    fireEvent.change(screen.getByLabelText('Value area percent'), { target: { value: '80' } })
    expect(queries.at(-1)).toMatchObject({ symbol: 'RELIANCE', period: 'week', value_area_pct: 80 })
  })
})
