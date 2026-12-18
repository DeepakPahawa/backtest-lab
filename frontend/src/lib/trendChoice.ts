/** The choices every trend-plan page offers: which saved strategy gives the signal, its
 * parameters, the first / last year simulated (blank = all stored data), and entry filters
 * the buy signal must also pass within `filter_within` bars (none = the strategy alone). */
export interface TrendChoice {
  strategy: string
  strategy_params: Record<string, number | string | boolean>
  start_year: number | null
  end_year: number | null
  entry_filters: string[]
  filter_within: number
}

export const INITIAL_CHOICE: TrendChoice = {
  strategy: '',
  strategy_params: {},
  start_year: null,
  end_year: null,
  entry_filters: [],
  filter_within: 10,
}
