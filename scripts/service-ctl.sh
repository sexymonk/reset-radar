#!/bin/sh
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
UID_NUM=$(id -u)
LA_DIR="$HOME/Library/LaunchAgents"
MON_LABEL="com.resetradar.monitor"
WEB_LABEL="com.resetradar.server"
APP_LABEL="com.resetradar.app"
MON_PLIST="$LA_DIR/$MON_LABEL.plist"
WEB_PLIST="$LA_DIR/$WEB_LABEL.plist"
APP_PLIST="$LA_DIR/$APP_LABEL.plist"
PY_BIN="${RESET_RADAR_PYTHON:-$REPO_DIR/.venv/bin/python}"
APP_BIN="${RESET_RADAR_APP:-$HOME/Applications/ResetRadar.app/Contents/MacOS/ResetRadar}"

write_plists() {
  mkdir -p "$LA_DIR" "$REPO_DIR/state"
  cat > "$MON_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$MON_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY_BIN</string>
    <string>-m</string>
    <string>reset_radar.cli</string>
    <string>check</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>RESET_RADAR_HOME</key><string>$REPO_DIR</string>
  </dict>
  <key>WorkingDirectory</key><string>$REPO_DIR</string>
  <key>StartInterval</key><integer>720</integer>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$REPO_DIR/state/monitor.stdout.log</string>
  <key>StandardErrorPath</key><string>$REPO_DIR/state/monitor.stderr.log</string>
</dict>
</plist>
PLIST

  cat > "$WEB_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$WEB_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY_BIN</string>
    <string>-m</string>
    <string>reset_radar.cli</string>
    <string>serve</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>RESET_RADAR_HOME</key><string>$REPO_DIR</string>
  </dict>
  <key>WorkingDirectory</key><string>$REPO_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$REPO_DIR/state/server.stdout.log</string>
  <key>StandardErrorPath</key><string>$REPO_DIR/state/server.stderr.log</string>
</dict>
</plist>
PLIST

  if [ -x "$APP_BIN" ]; then
    cat > "$APP_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$APP_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$APP_BIN</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key><false/>
  </dict>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$REPO_DIR/state/app.stdout.log</string>
  <key>StandardErrorPath</key><string>$REPO_DIR/state/app.stderr.log</string>
</dict>
</plist>
PLIST
  fi
}

bootout_one() { launchctl bootout "gui/$UID_NUM/$1" 2>/dev/null || true; }
bootstrap_one() { launchctl bootstrap "gui/$UID_NUM" "$1"; }

case "${1:-status}" in
  install-plists)
    write_plists
    echo "Generated LaunchAgents under $LA_DIR"
    ;;
  start)
    write_plists
    bootout_one "$APP_LABEL"
    bootout_one "$MON_LABEL"
    bootout_one "$WEB_LABEL"
    bootstrap_one "$WEB_PLIST"
    bootstrap_one "$MON_PLIST"
    [ -f "$APP_PLIST" ] && bootstrap_one "$APP_PLIST"
    echo "Started ResetRadar services (http://127.0.0.1:18790)"
    ;;
  stop)
    bootout_one "$APP_LABEL"
    bootout_one "$WEB_LABEL"
    bootout_one "$MON_LABEL"
    pkill -x ResetRadar 2>/dev/null || true
    echo "Stopped ResetRadar services"
    ;;
  restart)
    "$0" stop
    sleep 1
    "$0" start
    ;;
  status)
    launchctl list | grep -E "com\.resetradar\.(monitor|server|app)" || echo "(not loaded)"
    curl -sS --max-time 3 http://127.0.0.1:18790/api/health 2>&1 || echo "server unreachable"
    echo ""
    ;;
  logs)
    for f in server.stdout.log monitor.stdout.log monitor.stderr.log app.stderr.log; do
      [ -f "$REPO_DIR/state/$f" ] && echo "=== $f ===" && tail -n 20 "$REPO_DIR/state/$f"
    done
    ;;
  *)
    echo "Usage: $0 {install-plists|start|stop|restart|status|logs}" >&2
    exit 2
    ;;
esac
