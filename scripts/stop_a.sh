#!/usr/bin/env bash
# Graceful stop of the System A web process (port 8767), DRY-RUN only.
# Order: SIGTERM -> (uvicorn triggers lifespan finally: state.ready=False,
# scheduler.shutdown(), in-flight run_stage events settle) -> wait -> verify.
# ABSOLUTELY NO kill -9: a hard kill would lose the断点续跑 (resume) event trail.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
PORT="${PORT:-8767}"
WAIT_S="${WAIT_S:-20}"

# Locate the process owning the A port (or the uvicorn command as fallback).
pids=""
if command -v lsof >/dev/null 2>&1; then
  pids="$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true)"
fi
if [ -z "$pids" ]; then
  pids="$(pgrep -f 'uvicorn content_factory.api:app' 2>/dev/null || true)"
fi

if [ -z "$pids" ]; then
  echo "[stop_a] no process listening on $PORT and no uvicorn A process found. Nothing to do."
  exit 0
fi

echo "[stop_a] sending SIGTERM to PID(s): $(echo "$pids" | tr '\n' ' ')"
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
    echo "[stop_a] process(es) exited gracefully. DB connections closed by lifespan."
    exit 0
  fi
  sleep 1
done

echo "[stop_a] WARNING: PID(s)$alive still alive after ${WAIT_S}s." >&2
echo "[stop_a] Refusing kill -9 by design (would break resume/event integrity)." >&2
echo "[stop_a] Investigate manually, then re-run this script." >&2
exit 1
