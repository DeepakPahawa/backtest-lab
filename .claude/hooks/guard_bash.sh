#!/usr/bin/env bash
# PreToolUse(Bash): block commands that trade real money, leak secrets or destroy data.
# Prints a PreToolUse decision as JSON; silent (allow-as-usual) otherwise.
set -euo pipefail
cmd=$(jq -r '.tool_input.command // ""')

decide() {  # $1 = deny|ask, $2 = reason
  jq -n --arg d "$1" --arg r "$2" \
    '{hookSpecificOutput:{hookEventName:"PreToolUse",permissionDecision:$d,permissionDecisionReason:$r}}'
  exit 0
}

has() { grep -Eq -- "$1" <<<"$cmd"; }

# --- real money / broker state -------------------------------------------------------------
if has 'backtestlab[[:space:]]+live[[:space:]]+run' && ! has '--dry-run'; then
  decide deny "Live run without --dry-run places real Kite orders. Use --dry-run, or ask the user to run it."
fi
if has 'backtestlab[[:space:]]+live[[:space:]]+(arm|kill|reconcile)'; then
  decide deny "Changes live trading state on the real account. The user must run this themselves."
fi
if has 'backtestlab[[:space:]]+kite[[:space:]]+(login|logout)'; then
  decide deny "Kite login/logout is the user's to do."
fi
if has 'backtestlab[[:space:]]+live[[:space:]]+watchlist[[:space:]]+[^|;&[:space:]]'; then
  decide ask "Replaces the live watchlist."
fi

# --- secrets --------------------------------------------------------------------------------
if has '(^|[[:space:]/])\.env([[:space:]"'"'"';|&]|$)' || has '\.kite_session'; then
  decide deny "Touches .env or the Kite session file (secrets). Use .env.example for variable names."
fi

# --- destructive ----------------------------------------------------------------------------
if has 'docker[[:space:]]+compose[[:space:]]+down.*[[:space:]]-v' || has 'rm[[:space:]]+-[a-zA-Z]*r[a-zA-Z]*[[:space:]].*data_store'; then
  decide deny "Deletes stored market data / database volumes."
fi
if has 'git[[:space:]]+push.*(--force|[[:space:]]-f([[:space:]]|$))' || has 'git[[:space:]]+(reset[[:space:]]+--hard|clean[[:space:]]+-[a-zA-Z]*f)'; then
  decide ask "Rewrites or discards git history/work."
fi

# --- golden regeneration only on purpose ----------------------------------------------------
if has 'UPDATE_GOLDEN=1' || has 'make[[:space:]]+golden-update'; then
  decide ask "Regenerates golden files; every moved number must be explained (/golden-update)."
fi
exit 0
