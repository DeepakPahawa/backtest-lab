/** The choices every trend-plan page offers: which saved strategy gives the signal, its
 * parameters, and the first / last year simulated. Blank years mean all stored data. */
export interface TrendChoice {
  strategy: string
  strategy_params: Record<string, number | string | boolean>
  start_year: number | null
  end_year: number | null
}

export const INITIAL_CHOICE: TrendChoice = {
  strategy: '',
  strategy_params: {},
  start_year: null,
  end_year: null,
}
