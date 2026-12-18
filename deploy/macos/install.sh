#!/bin/sh
# One command to make the ETF alerts run by themselves on this Mac:
#   deploy/macos/install.sh
# It installs the API and the scheduler as login-time launchd agents that restart if they stop,
# then prints a checklist of what (if anything) is still missing. Run it yourself: it changes
# ~/Library/LaunchAgents. Safe to run again (it restarts the agents, e.g. after editing your
# env file).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
project=$(cd "$here/../.." && pwd)
uv=$(command -v uv) || { echo "uv not found on PATH" >&2; exit 1; }
agents="$HOME/Library/LaunchAgents"
mkdir -p "$agents" "$project/data_store/logs"
for name in api scheduler; do
  label="com.backtestlab.$name"
  out="$agents/$label.plist"
  sed -e "s#__UV__#$uv#g" -e "s#__PROJECT_DIR__#$project#g" "$here/$label.plist" > "$out"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$out"
  echo "started $label (log: $project/data_store/logs/$name.log)"
done

echo
echo "Checking the setup (the API needs a few seconds to start)..."
sleep 6
cd "$project"
"$uv" run backtestlab alerts doctor || true
