---
name: new-strategy
description: Create or rework a backtest-lab strategy from an idea, merging duplicates and keeping the catalogue consistent (ETF Trend, ETF Income, Stock Trend Income style). Use when the user asks for a new strategy, a strategy builder, or to merge/rename strategies.
argument-hint: "<idea, e.g. 'gap-down reversal for NIFTY 200 stocks'>"
context: fork
agent: strategy-builder
---
Build this strategy: $ARGUMENTS

Follow your procedure: catalogue check first (merge instead of copy, keep retired names as
aliases), rules + risk + metadata, tests with a no-lookahead truncation test, then return your
standard report.
