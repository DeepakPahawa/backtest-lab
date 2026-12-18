#!/usr/bin/env bash
# PostToolUse(Edit|Write|MultiEdit) on backtestlab/strategies/*.yaml|*.py: the strategy must still
# load and the catalogue rules must hold (title + family, no duplicate rules, stock strategies have
# a stop). Silent on success; exit 2 with the failures so Claude fixes them. ~3 s.
set -uo pipefail
input=$(cat)
file=$(jq -r '.tool_input.file_path // ""' <<<"$input")
case "$file" in
  */backtestlab/strategies/*.yaml|*/backtestlab/strategies/*.yml|*/backtestlab/strategies/*.py) ;;
  *) exit 0 ;;
esac
[[ -f "$file" ]] || exit 0
root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
cd "$root" || exit 0
uv=$(command -v uv) || exit 0

if ! out=$("$uv" run --quiet backtestlab strategy list 2>&1 >/dev/null); then
  echo "A strategy file no longer loads:" >&2
  head -8 <<<"$out" >&2
  exit 2
fi
if ! out=$("$uv" run --quiet pytest backtestlab/tests/test_strategy_catalog.py -q -x --no-header -p no:cacheprovider 2>&1); then
  echo "Strategy catalogue rules failed (.claude/rules/strategy-catalog.md):" >&2
  grep -E "^(E |FAILED)" <<<"$out" | head -10 >&2
  exit 2
fi
exit 0
