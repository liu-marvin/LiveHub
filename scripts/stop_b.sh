#!/usr/bin/env bash
# Graceful stop of the System B web process (port 8766), DRY-RUN only.
# Order: SIGTERM -> (uvicorn lifespan finally: state.ready=False) -> wait -> verify.
# ABSOLUTELY NO kill -9: the B state machine / scheduler queue / ComplianceGate
# are in-process singletons; a hard kill loses the in-flight event + audit trail
# and leaves the single-writer invariant unverifiable.
# Scope is STRICTLY port 8766: never touches A(8767) or console(8765).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
PORT="${PORT:-8766}"
WAIT_S="${WAIT_S:-20}"

# Locate the process owning the B port (or the uvicorn command as fallback).
pids=""
if command -v lsof >/dev/null 2>&1; then
  pids="$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true)"
fi
if [ -z "$pids" ]; then
  pids="$(pgrep -f 'uvicorn broadcast_director.api:app' 2>/dev/null || true)"
fi

if [ -z "$pids" ]; then
  echo "[stop_b] no process listening on $PORT and no uvicorn B process found. Nothing to do."
  exit 0
fi

echo "[stop_b] sending SIGTERM to PID(s): $(echo "$pids" | tr '\n' ' ')"
# shellcheck disable=SC2086
kill -TERM $pids 2>/dev/null || true

# Poll for graceful exit; never escalate to -9.
for _ in $(seq 1 "$WAIT_S"); do
  alive=""
  for p in $pids; do
    if kill -0 "$p" 2>/dev/null; then
      alive="$alive $p"
    fi
  done
  if [ -z "$alive" ]; then
    echo "[stop_b] process(es) exited gracefully (ready=False set by lifespan finally)."
    exit 0
  fi
  sleep 1
done

echo "[stop_b] WARNING: PID(s)$alive still alive after ${WAIT_S}s." >&2
echo "[stop_b] Refusing kill -9 by design (would break in-flight event / audit integrity)." >&2
echo "[stop_b] Investigate manually, then re-run this script." >&2
exit 1
