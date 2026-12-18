import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import EmaVpCross from './EmaVpCross'

const sent: Record<string, unknown>[] = []
let data: Record<string, unknown> | undefined

const cross = (time: string, go: boolean, divergence = false) => ({
  time,
  close: 100,
  setup_low: 95,
  vol_ratio: 2,
  divergence,
  vp_level: true,
  volume: true,
  liquid: true,
  go,
})

vi.mock('recharts', async (orig) => {
  const mod = (await orig()) as Record<string, unknown>
  return { ...mod, ResponsiveContainer: () => null } // jsdom has no layout
})

vi.mock('../api/hooks', () => ({
  useEmaVpSymbols: () => ({
    data: [
      {
        symbol: 'RELIANCE',
        kind: 'stock',
        name: 'Refineries',
        first: '2000-01-03',
        last: '2026-12-18',
      },
      {
        symbol: 'NIFTYBEES',
        kind: 'etf',
        name: 'Nifty 50 ETF',
        first: '2021-12-07',
        last: '2026-12-18',
      },
    ],
  }),
  usePlugins: () => ({
    data: {
      strategies: [
        {
          name: 'any_ema_vp_cross',
          params_schema: {
            properties: {
              fast: { type: 'integer', default: 9, title: 'Fast' },
              use_div: { type: 'integer', default: 1, title: 'Use Div' },
            },
          },
        },
      ],
    },
  }),
  useEmaVpCross: () => ({
    mutate: (body: Record<string, unknown>) => sent.push(body),
    data,
    isPending: false,
    error: null,
  }),
}))

const page = (url = '/ema-vp-cross') =>
  render(
    <MemoryRouter initialEntries={[url]}>
      <EmaVpCross />
    </MemoryRouter>,
  )

beforeEach(() => {
  sent.length = 0
  data = undefined
})

describe('EmaVpCross', () => {
  it('lists stocks and ETFs and sends only the request', () => {
    page('/ema-vp-cross?symbol=niftybees')
    expect(screen.getByRole('button', { name: 'Stocks (1)' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'ETFs (1)' })).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Use Div'), { target: { value: '0' } })
    fireEvent.change(screen.getByLabelText('From year'), { target: { value: '2023' } })
    fireEvent.click(screen.getByRole('button', { name: 'Run' }))
    expect(sent).toEqual([
      {
        symbol: 'NIFTYBEES',
        strategy_params: { use_div: 0 },
        start_year: 2023,
        end_year: null,
        capital: 1_000_000,
        costs: true,
      },
    ])
  })

  it('shows the server result: counts, checks and trades', () => {
    data = {
      symbol: 'RELIANCE',
      kind: 'stock',
      run_id: 'abcdef123456',
      first_day: '2020-01-01',
      last_day: '2026-12-18',
      params: { fast: 9, slow: 26, use_div: 0, use_vp: 1, vol_mult: 1.5 },
      summary: { trades: 1, win_rate: 100, net_pnl: 5000 },
      bars: [],
      crosses: [
        cross('2024-01-05T00:00:00+05:30', true),
        cross('2024-03-05T00:00:00+05:30', false),
      ],
      trades: [
        {
          entry_time: '2024-01-08T00:00:00+05:30',
          entry_price: 101,
          exit_time: '2024-02-01T00:00:00+05:30',
          exit_price: 110,
          quantity: 10,
          net_pnl: 5000,
          return_pct: 8.9,
          exit_reason: 'SIGNAL',
          outcome: 'SUCCESS',
        },
      ],
      equity: [],
      notes: [],
    }
    page()
    expect(screen.getByText('Every EMA 9/26 cross up · 1 of 2 passed')).toBeTruthy()
    expect(screen.getAllByText('off')).toHaveLength(2) // use_div = 0: divergence column is off
    expect(screen.getByText('Go')).toBeTruthy()
    expect(screen.getByText('Trades · 1')).toBeTruthy()
  })
})
