#!/bin/sh
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
LA_DIR="$HOME/Library/LaunchAgents"

if [ "$(uname -s)" = "Darwin" ]; then
  "$REPO_DIR/scripts/service-ctl.sh" stop 2>/dev/null || true
  rm -f "$LA_DIR/com.resetradar.monitor.plist" \
        "$LA_DIR/com.resetradar.server.plist" \
        "$LA_DIR/com.resetradar.app.plist"
  rm -rf "$HOME/Applications/ResetRadar.app"
fi

echo "Uninstalled ResetRadar LaunchAgents and app bundle."
echo "Local config.json and state/ were preserved under $REPO_DIR (delete manually if desired)."
