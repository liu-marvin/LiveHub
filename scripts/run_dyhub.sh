#!/usr/bin/env bash
# Start vendored dyhub event hub (port 8757) in FOREGROUND.
# Configuration comes from the process environment; no credentials are stored here.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/vendor/dyhub"

NPM_BIN="${NPM_BIN:-/opt/homebrew/bin/npm}"
if [ ! -x "$NPM_BIN" ]; then
  NPM_BIN="$(command -v npm || true)"
fi
if [ -z "$NPM_BIN" ]; then
  echo "[run_dyhub] npm not found; set NPM_BIN to the npm binary." >&2
  exit 2
fi

export DYHUB_PORT="${DYHUB_PORT:-8757}"
echo "[run_dyhub] dyhub control plane on port $DYHUB_PORT"
exec "$NPM_BIN" start
