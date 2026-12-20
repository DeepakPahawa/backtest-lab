import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { SymbolStats } from '../api/types'
import { ResultTabs } from './TradeStats'

const row = (symbol: string): SymbolStats => ({
  symbol,
  asset_class: 'IT',
  signals: 2,
  wins: 1,
  losses: 1,
  open: 0,
  no_entry: 0,
  win_rate_pct: 50,
  avg_win_pct: 5,
  avg_loss_pct: -5,
  best_pct: 5,
  worst_pct: -5,
  avg_days_held: 5,
  signal_list: [
    {
      signal_date: '2024-03-04',
      outcome: 'WIN',
      entry_date: '2024-03-05',
      entry_price: 100,
      exit_date: '2024-03-12',
      exit_price: 105,
      pnl_pct: 5,
      days_held: 5,
      reason: 'Target hit',
    },
    {
      signal_date: '2024-04-01',
      outcome: 'LOSS',
      entry_date: '2024-04-02',
      entry_price: 100,
      exit_date: '2024-04-09',
      exit_price: 95,
      pnl_pct: -5,
      days_held: 5,
      reason: 'Stop-loss hit',
    },
  ],
})

describe('ResultTabs', () => {
  it('opens an instrument to list its signals with passed / failed results', () => {
    render(
      <ResultTabs
        overview={<p>fund overview</p>}
        rows={[row('INFY')]}
        summary={row('INFY')}
        noun="Stock"
        exits={['Trailing stop 8% below the highest high']}
      />,
    )
    expect(screen.getByText('fund overview')).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: 'Trade stats' }))
    expect(screen.getByText(/Trailing stop 8%/)).toBeTruthy()
    expect(screen.queryByText('Passed')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Signals of INFY' }))
    expect(screen.getByText('Passed')).toBeTruthy()
    expect(screen.getByText('Failed')).toBeTruthy()
    expect(screen.getByText('Stop-loss hit')).toBeTruthy()
    expect(screen.queryByText('Missed')).toBeNull()
    expect(screen.getByText('All Stocks')).toBeTruthy()
  })
})
