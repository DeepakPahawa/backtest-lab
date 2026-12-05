# Cost-model assumptions

`backtestlab backtest run`, the API and the experiments use the `zerodha` cost model by default:
Zerodha's published charges. (The quick `backtestlab strategy run` has **no costs or slippage**,
by design: it is for iterating on signals.) Zero costs make nearly any intraday strategy look
profitable. Read this page before trusting a net P&L.

## What is charged (per fill, each rounded to paise)

| Charge | Basis |
|---|---|
| Brokerage | Equity delivery: 0. Equity intraday, futures: 0.03% of turnover, max Rs 20 per order. Options: flat Rs 20 per order |
| STT / CTT | Delivery: both sides. Intraday equity: sell side. Futures and options: sell side (options on premium); long ITM options settled at expiry pay exercise STT on intrinsic value |
| Exchange transaction charges | % of turnover, NSE and BSE rates differ, by profile |
| SEBI turnover fee | Rs 10 per crore |
| Stamp duty | Buy side only |
| GST 18% | On brokerage + exchange charges + SEBI fees (+ DP charges) |
| DP charges | Rs 13 per scrip per delivery sell |

Rates live in `backtestlab/engine/config/zerodha_charges.yaml` as **dated versions**: each trade
uses the rates in force on its date (the file has the 1 Oct 2024 NSE / STT revision and the
2026-04-01 F&O STT revision). Override with `DATA_DIR/zerodha_charges.yaml` or `--charges-file`.
**These rates are maintained by hand from Zerodha's and the exchanges' published schedules; check
them against zerodha.com/charges before relying on a result, and add a new dated version when
they change** rather than editing an old one.

## Product

`equity_product=auto` (default): a same-day round trip is charged as intraday (MIS), anything
held overnight as delivery (CNC). Cash-equity shorts exist only intraday by default and are
squared off at the close.

## Slippage

`--slippage none | ticks | pct | atr | fixed_bps` (API: `costs.slippage_model`). **The default is
`none`**: a run without it has zero slippage, which flatters high-turnover and illiquid
strategies. Pass e.g. `--slippage fixed_bps --slip bps=5`. (The `COSTS__*` variables in
`.env.example` are defined in `settings.py` but not yet applied by the CLI or API.) Slippage
is booked as a cost, charges are computed on the slipped price, and trade prices stay at the
reference price.

## What is not modelled

- **Market impact and liquidity**: every order fills in full at the bar's price. A 10-lakh order in
  an illiquid small-cap fills as easily as one in RELIANCE. Use the universe `min_avg_volume`
  filter and your own judgement; position-size caps (`per_symbol_cap_pct`) help.
- **Intrabar order**: when a bar touches both stop and target, the rule decides (`stop_first`
  by default, the pessimistic choice).
- **Circuit limits, trade-to-trade segment, ban periods, T2T / ASM / GSM restrictions.**
- **Margin (SPAN / exposure)**: approximated as a flat % of notional (`MarginConfig`: futures 15%, written options 15%, intraday equity shorts 20%).
- **Brokerage plans other than Zerodha's standard one**, and taxes on gains (STCG / LTCG).
- **Dividends** (prices are as Kite delivers them; see [limitations.md](limitations.md)).

`backtestlab backtest run ... --explain 5` prints sampled trades with both fills and every
charge, so you can reconcile them against a real contract note.
