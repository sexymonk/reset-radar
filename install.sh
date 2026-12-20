#!/bin/sh
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
cd "$REPO_DIR"

echo "=== 1. Setting up Python virtual environment ==="
PYTHON_CMD=""
for cand in python3.12 python3.11 python3.10 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>/dev/null; then
      PYTHON_CMD="$cand"
      break
    fi
  fi
done
if [ -z "$PYTHON_CMD" ]; then
  echo "Error: Python 3.10+ is required." >&2
  exit 1
fi

if [ ! -d "$REPO_DIR/.venv" ]; then
  "$PYTHON_CMD" -m venv "$REPO_DIR/.venv"
fi
"$REPO_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$REPO_DIR/.venv/bin/pip" install --quiet -e "$REPO_DIR"

echo "=== 2. Preparing local config.json ==="
if [ ! -f "$REPO_DIR/config.json" ]; then
  cp "$REPO_DIR/config.example.json" "$REPO_DIR/config.json"
  echo "Created config.json from config.example.json"
else
  echo "Keeping existing config.json"
fi

echo "=== 3. Building native macOS Menu Bar App (if on macOS with swiftc) ==="
if [ "$(uname -s)" = "Darwin" ] && command -v swiftc >/dev/null 2>&1; then
  "$REPO_DIR/macos-app/build-app.sh" "$HOME/Applications/ResetRadar.app"
  echo "=== 4. Installing & starting macOS LaunchAgents ==="
  "$REPO_DIR/scripts/service-ctl.sh" start
  echo "Done! ResetRadar is now running in your Menu Bar and at http://127.0.0.1:18790"
else
  echo "Non-macOS or swiftc unavailable; skipping native Menu Bar build."
  echo "Run manually:"
  echo "  $REPO_DIR/.venv/bin/reset-radar check"
  echo "  $REPO_DIR/.venv/bin/reset-radar serve"
fi
