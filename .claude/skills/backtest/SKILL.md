---
name: backtest
description: Run a backtest, strategy comparison, leaderboard, BTST or ETF Top-N simulation on local data and return a short metrics summary. Use when the user asks how a strategy performed or wants numbers compared.
argument-hint: "<strategy> [symbols|--universe U] [--from date] [compare with ...]"
context: fork
agent: backtest-analyst
---
Analysis request: $ARGUMENTS

Run it with the backtestlab CLI on the local store and return your standard compact report.
If the request is ambiguous (no period, no universe), pick sensible defaults — NIFTY50,
last 3 years, daily — and state them in the report.
