import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import WatchAlerts from './WatchAlerts'

const save = vi.fn()
const scan = vi.fn()
let selection: Record<string, unknown>

vi.mock('../api/hooks', () => ({
  useEtfs: () => ({
    data: [
      {
        symbol: 'GOLDBEES',
        asset_class: 'COMMODITY',
        kind: 'GOLD',
        name: 'Gold',
        in_my_list: true,
      },
      { symbol: 'ITBEES', asset_class: 'EQUITY', kind: '', name: 'IT', in_my_list: true },
    ],
  }),
  useAlertSelection: () => ({ data: selection }),
  useSaveAlertSelection: () => ({ mutate: save, isError: false }),
  useScanAlerts: () => ({ mutate: scan, isPending: false, isError: false }),
}))

const base = {
  symbols: ['GOLDBEES', 'ITBEES'],
  enabled: true,
  kite_logged_in: true,
  calendar_covers_year: true,
  last_scan: null,
}

describe('WatchAlerts', () => {
  beforeEach(() => {
    save.mockReset()
    scan.mockReset()
    selection = base
  })

  it('saves the list without an ETF when its chip is clicked', () => {
    render(<WatchAlerts />)
    fireEvent.click(screen.getByRole('button', { name: 'GOLDBEES' }))
    expect(save.mock.calls[0][0]).toEqual(['ITBEES'])
  })

  it('never saves an empty list', () => {
    selection = { ...base, symbols: ['ITBEES'] }
    render(<WatchAlerts />)
    fireEvent.click(screen.getByRole('button', { name: 'ITBEES' }))
    expect(save).not.toHaveBeenCalled()
  })

  it('lists what the last scan triggered and warns when something is off', () => {
    selection = {
      ...base,
      enabled: false,
      kite_logged_in: false,
      calendar_covers_year: false,
      last_scan: {
        at: '2026-12-16T11:00:00+05:30',
        date: '2026-12-16',
        final: false,
        checked: 2,
        nifty_ok: true,
        nifty_note: 'NIFTYBEES 250.00 > SMA50 240.00',
        triggered: [{ symbol: 'GOLDBEES', price: 70.5 }],
        errors: [],
        notified: true,
      },
    }
    render(<WatchAlerts />)
    expect(screen.getByRole('cell', { name: 'GOLDBEES' })).toBeInTheDocument()
    expect(screen.getByText(/alert job is off/i)).toBeInTheDocument()
    expect(screen.getByText(/holiday list/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /log in to kite/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Scan now' })).toBeDisabled()
  })

  it('shows the kinds that are not built yet as disabled', () => {
    render(<WatchAlerts />)
    expect(screen.getByRole('button', { name: /Stocks/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Debt/ })).toBeDisabled()
  })
})
