#!/usr/bin/env bash
# PostToolUse(Edit|Write|MultiEdit): auto-fix + format the edited file (ruff for Python,
# prettier + oxlint for frontend TS/TSX/CSS), remember it for the Stop-time type check, and
# give a one-time golden-file nudge. Silent on success; exit 2 with concise remaining lint
# errors so Claude fixes them.
set -uo pipefail
input=$(cat)
file=$(jq -r '.tool_input.file_path // ""' <<<"$input")
sid=$(jq -r '.session_id // "nosession"' <<<"$input")
[[ -f "$file" ]] || exit 0

root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
cd "$root" || exit 0
state="${TMPDIR:-/tmp}/claude-btl"; mkdir -p "$state"

# Frontend: prettier + oxlint from frontend/node_modules (skip quietly if not installed).
case "$file" in
  */frontend/src/api/schema.d.ts) exit 0 ;;
  */frontend/src/*.ts|*/frontend/src/*.tsx|*/frontend/src/*.css)
    bin="$root/frontend/node_modules/.bin"
    [[ -x "$bin/prettier" ]] || exit 0
    "$bin/prettier" --write --log-level silent "$file" >/dev/null 2>&1
    echo "$file" >>"$state/$sid.edits"
    if [[ "$file" != *.css ]] && ! out=$("$bin/oxlint" --deny-warnings "$file" 2>&1); then
      echo "oxlint found problems:" >&2
      grep -E 'warning|error|×|⚠' <<<"$out" | head -15 >&2
      exit 2
    fi
    exit 0 ;;
esac

[[ "$file" == *.py ]] || exit 0
ruff="$root/.venv/bin/ruff"; [[ -x "$ruff" ]] || ruff="uv run ruff"

$ruff check --fix --quiet "$file" >/dev/null 2>&1
$ruff format --quiet "$file" >/dev/null 2>&1

echo "$file" >>"$state/$sid.edits"

if ! out=$($ruff check --output-format concise --quiet "$file" 2>&1); then
  echo "ruff left errors it could not auto-fix:" >&2
  head -15 <<<"$out" >&2
  exit 2
fi

# One reminder per session when a number-moving area is touched.
case "$file" in
  */backtestlab/engine/*|*/backtestlab/indicators/*|*/backtestlab/patterns/*|*/backtestlab/strategies/*|*/backtestlab/sdk/*)
    flag="$state/$sid.golden"
    if [[ ! -e "$flag" ]]; then
      touch "$flag"
      jq -n '{hookSpecificOutput:{hookEventName:"PostToolUse",additionalContext:"This area is pinned by golden files: run `make golden` before finishing; regenerate only via /golden-update with each moved number explained."}}'
    fi ;;
  */backtestlab/api/routes/*|*/backtestlab/api/app.py|*/backtestlab/api/schemas.py)
    flag="$state/$sid.apitypes"
    if [[ ! -e "$flag" ]]; then
      touch "$flag"
      jq -n '{hookSpecificOutput:{hookEventName:"PostToolUse",additionalContext:"API routes are the React app contract: run `make api-types` before finishing (the openapi snapshot test fails otherwise)."}}'
    fi ;;
esac
exit 0
