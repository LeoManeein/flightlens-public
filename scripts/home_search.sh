#!/usr/bin/env bash
# Keep `flightlens home` running on this Mac, so the server's free searches use this connection.
#   scripts/home_search.sh install | status | uninstall
set -euo pipefail
label=com.flightlens.home
root="$(cd "$(dirname "$0")/.." && pwd)"
plist="$HOME/Library/LaunchAgents/$label.plist"
log="$HOME/Library/Logs/flightlens-home.log"
case "${1:-}" in
  install)
    uv="$(command -v uv)" || { echo "uv isn't installed"; exit 1; }
    for k in FLIGHTLENS_URL HOME_ACCESS_CLIENT_ID HOME_ACCESS_CLIENT_SECRET; do
      grep -q "^$k=." "$root/.env" 2>/dev/null || { echo "Set $k in $root/.env first (README, \"Home searches\")"; exit 1; }
    done
    mkdir -p "$(dirname "$plist")" "$(dirname "$log")"
    cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>
    <string>$uv</string><string>run</string><string>--frozen</string><string>--no-dev</string><string>flightlens</string><string>home</string>
  </array>
  <key>WorkingDirectory</key><string>$root</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$log</string>
  <key>StandardErrorPath</key><string>$log</string>
</dict></plist>
PLIST
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    # bootout can return before the old helper is gone, and bootstrap fails until it is.
    for _ in $(seq 60); do
      launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 || break
      sleep 0.5
    done
    if launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
      echo "The old helper didn't stop. Run this again in a minute." >&2; exit 1
    fi
    launchctl bootstrap "gui/$(id -u)" "$plist"
    echo "Installed. It starts at login. Log: $log" ;;
  status)
    launchctl print "gui/$(id -u)/$label" 2>/dev/null | grep -E '^\s(state|pid) =' || echo "Not running"
    tail -n 5 "$log" 2>/dev/null || true ;;
  uninstall)
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    rm -f "$plist"; echo "Removed." ;;
  *) sed -n 2,3p "$0"; exit 1 ;;
esac
