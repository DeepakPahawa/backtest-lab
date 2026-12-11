#!/usr/bin/env bash
# Stop: mypy only the Python files Claude edited this session (not the user's other WIP).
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
while IFS= read -r f; do
  [[ -f "$f" && "$f" == *"/backtestlab/"* ]] && files+=("$f")
done < <(sort -u "$list")
[[ ${#files[@]} -gt 0 ]] || { : >"$list"; exit 0; }

mypy="$root/.venv/bin/mypy"; [[ -x "$mypy" ]] || mypy="uv run mypy"
out=$($mypy --no-error-summary "${files[@]}" 2>&1 | grep -E 'error:' || true)
if [[ -n "$out" ]]; then
  echo "mypy errors in files you edited (fix before finishing):" >&2
  head -15 <<<"$out" >&2
  exit 2
fi
: >"$list"
exit 0
