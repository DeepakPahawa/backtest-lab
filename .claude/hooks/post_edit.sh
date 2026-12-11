#!/usr/bin/env bash
# PostToolUse(Edit|Write|MultiEdit): auto-fix + format the edited Python file with ruff,
# remember it for the Stop-time type check, and give a one-time golden-file nudge.
# Silent on success; exit 2 with concise remaining lint errors so Claude fixes them.
set -uo pipefail
input=$(cat)
file=$(jq -r '.tool_input.file_path // ""' <<<"$input")
sid=$(jq -r '.session_id // "nosession"' <<<"$input")
[[ "$file" == *.py && -f "$file" ]] || exit 0

root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
cd "$root" || exit 0
ruff="$root/.venv/bin/ruff"; [[ -x "$ruff" ]] || ruff="uv run ruff"

$ruff check --fix --quiet "$file" >/dev/null 2>&1
$ruff format --quiet "$file" >/dev/null 2>&1

state="${TMPDIR:-/tmp}/claude-btl"; mkdir -p "$state"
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
esac
exit 0
