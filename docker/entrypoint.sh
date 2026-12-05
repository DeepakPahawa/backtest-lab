#!/bin/sh
# Container entrypoint: optionally seed demo data once, then run the command.
set -eu

if [ "${SEED_SAMPLE_DATA:-false}" = "true" ]; then
    # --if-empty: never touches a store that already holds candles (real or sample)
    backtestlab sample load --if-empty || echo "sample data load failed; continuing" >&2
fi

exec "$@"
