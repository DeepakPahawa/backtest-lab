#!/usr/bin/env bash
# Stop: type-check only what Claude edited this session (not the user's other WIP):
# mypy on edited backtestlab/*.py, and `tsc -b` once if any frontend/src file was edited.
# Blocks the stop once with the first errors; clears the list when clean.
set -uo pipefail
input=$(cat)
[[ $(jq -r '.stop_hook_active // false' <<<"$input") == "true" ]] && exit 0
sid=$(jq -r '.session_id // "nosession"' <<<"$input")
list="${TMPDIR:-/tmp}/claude-btl/$sid.edits"
[[ -s "$list" ]] || exit 0

root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
cd "$root" || exit 0
files=()
web=0
while IFS= read -r f; do
  [[ -f "$f" && "$f" == *"/backtestlab/"* && "$f" == *.py ]] && files+=("$f")
  [[ "$f" == *"/frontend/src/"* ]] && web=1
done < <(sort -u "$list")

out=""
if [[ ${#files[@]} -gt 0 ]]; then
  mypy="$root/.venv/bin/mypy"; [[ -x "$mypy" ]] || mypy="uv run mypy"
  out=$($mypy --no-error-summary "${files[@]}" 2>&1 | grep -E 'error:' || true)
fi
if [[ $web == 1 && -x "$root/frontend/node_modules/.bin/tsc" ]]; then
  tsc_out=$(cd "$root/frontend" && node_modules/.bin/tsc -b 2>&1 | grep -E 'error TS' || true)
  [[ -n "$tsc_out" ]] && out+=$'\n'"$tsc_out"
fi
out=$(sed '/^$/d' <<<"$out")
if [[ -n "$out" ]]; then
  echo "type errors in files you edited (fix before finishing):" >&2
  head -15 <<<"$out" >&2
  exit 2
fi
: >"$list"
exit 0
