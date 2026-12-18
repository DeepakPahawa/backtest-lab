#!/usr/bin/env bash
# PostToolUse(Bash): after a successful daily `backtestlab data fetch` / `data import`, check the
# fetched series against a second source (scripts/vendor_history.py validate). Agreement →
# one-line context for Claude; a MISMATCH → exit 2 so Claude must address it. Silent for any
# other command. Universes are sampled (10 symbols spread across the list).
set -uo pipefail
input=$(cat)
cmd=$(jq -r '.tool_input.command // ""' <<<"$input")
grep -Eq 'backtestlab[[:space:]]+data[[:space:]]+(fetch|import)' <<<"$cmd" || exit 0
out=$(jq -r '(.tool_response.stdout // .tool_response.output // "") | tostring' <<<"$input")
grep -Eq '^Done: [1-9]|Imported [1-9]' <<<"$out" || exit 0   # nothing written

root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
cd "$root" || exit 0

# Parse the command with shlex: prints "primary|exchange|raw|symbols|universe|from" or nothing.
plan=$(python3 - "$cmd" <<'PY'
import shlex, sys
try:
    argv = shlex.split(sys.argv[1].split("&&")[0].split(";")[0].split("|")[0])
except ValueError:
    sys.exit(0)
if "data" not in argv:
    sys.exit(0)
argv = argv[argv.index("data") + 1:]
sub, opts, pos = argv[0], {}, []
i = 1
while i < len(argv):
    a = argv[i]
    if a.startswith("--") and "=" in a:
        k, v = a.split("=", 1); opts[k] = v
    elif a.startswith("-") and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
        opts[a] = argv[i + 1]; i += 1
    elif a.startswith("-"):
        opts[a] = ""
    else:
        pos.append(a)
    i += 1
interval = opts.get("--interval", "day" if sub == "fetch" else "1min").lower()
if interval not in ("day", "1d", "d", "1day") or "--resume" in opts or "--continuous" in opts:
    sys.exit(0)
ex = (opts.get("--exchange") or opts.get("-x") or ("NSE" if sub == "fetch" else "NFO")).upper()
if ex not in ("NSE", "BSE"):
    sys.exit(0)
if sub == "fetch":
    sym, uni, frm = opts.get("--symbols", ""), opts.get("--universe", ""), opts.get("--from", "")
    print(f"kite|{ex}|0|{sym}|{uni}|{frm[:10]}")
elif sub == "import" and opts.get("--symbol"):
    path = pos[0] if pos else ""
    primary = "yahoo" if "/vendor/yahoo/" in path else "nse" if "/vendor/nse/" in path else "import"
    raw = "1" if opts.get("--adjustment", "raw") == "raw" else "0"
    print(f"{primary}|{ex}|{raw}|{opts['--symbol']}||")
PY
)
[[ -n "$plan" ]] || exit 0
IFS='|' read -r primary exchange raw symbols universe from <<<"$plan"

if [[ -n "$universe" ]]; then  # same resolver `data fetch --universe` uses
  sample=$(uv run --quiet python -c '
import sys
from backtestlab.data.universe import load_universe
from backtestlab.settings import get_settings
s = load_universe(sys.argv[1], get_settings().data_dir)
k = min(10, len(s))
print(",".join(s[round(i * (len(s) - 1) / max(k - 1, 1))] for i in range(k)))' "$universe" 2>/dev/null)
  symbols="${symbols:+$symbols,}$sample"
fi
[[ -n "$symbols" ]] || exit 0

args=(validate --symbols "$symbols" --exchange "$exchange" --primary "$primary")
[[ "$raw" == 1 ]] && args+=(--raw)
[[ -n "$from" ]] && args+=(--from "$from")
report=$(uv run --quiet python scripts/vendor_history.py "${args[@]}" 2>&1)
code=$?
summary=$(head -40 <<<"$report")

if [[ $code -eq 1 ]]; then
  {
    echo "Cross-source validation found disagreements (rules: .claude/rules/data-history.md):"
    echo "$summary"
    echo "Explain each MISMATCH (split/bonus day? old-data years? wrong symbol?) before using the data."
  } >&2
  exit 2
fi
jq -n --arg c "Cross-source validation of the fetched daily data:
$summary" '{hookSpecificOutput:{hookEventName:"PostToolUse",additionalContext:$c}}'
exit 0
