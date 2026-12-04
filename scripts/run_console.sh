#!/usr/bin/env bash
# Start the console single shell (port 8765) in FOREGROUND, real runtime only.
# - env / provider_mode are server-written; never taken from a client.
# - refuses to start unless config is GRAY/LIVE with provider_mode=real.
# - SINGLE PROCESS (--workers 1): one route table / one set of read-only B+M handles.
# - The shell is the OPERATIONS face, NOT the playout data plane: if this shell
#   goes down, System A / B playout is unaffected. It NEVER probes A/B upstreams
#   in /ready (D-B2 / D-B6); /api/* forwarding is longest-prefix only.
# - The launcher creates NO business DB file and runs NO migrate. If B/M DB files
#   are not instantiated, /ready answering 503 is expected (read-only probe).
# - DyHub (8757) is started alongside for the Web iframe, as a separate process.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"
PORT="${PORT:-8765}"
DYHUB_PORT="${DYHUB_PORT:-8757}"
DYHUB_LOG="${DYHUB_LOG:-/tmp/livehub_dyhub_auto.log}"
export DYHUB_PORT

env_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["env"])' "$POLICY")"
mode_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["provider_mode"])' "$POLICY")"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo "[run_console] ABORT: env=$env_val provider_mode=$mode_val — GRAY/LIVE + real required." >&2
  exit 2
fi

export LIVEHUB_ENV="$env_val"
export PROVIDER_MODE=real
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

DYHUB_PID=""
UVICORN_PID=""
cleanup_done=0

dyhub_listening() {
  "$PY" -c 'import socket,sys; s=socket.socket(); s.settimeout(0.3); sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)' "$DYHUB_PORT"
}

shutdown() {
  if [ "$cleanup_done" -eq 1 ]; then return 0; fi
  cleanup_done=1
  trap - EXIT INT TERM
  if [ -n "$UVICORN_PID" ] && kill -0 "$UVICORN_PID" 2>/dev/null; then
    kill -TERM "$UVICORN_PID" 2>/dev/null || true
  fi
  if [ -n "$DYHUB_PID" ] && kill -0 "$DYHUB_PID" 2>/dev/null; then
    kill -TERM "$DYHUB_PID" 2>/dev/null || true
  fi
  if [ -n "$UVICORN_PID" ]; then wait "$UVICORN_PID" 2>/dev/null || true; fi
  if [ -n "$DYHUB_PID" ]; then wait "$DYHUB_PID" 2>/dev/null || true; fi
}

trap shutdown EXIT INT TERM

echo "[run_console] LIVEHUB_ENV=$LIVEHUB_ENV PROVIDER_MODE=$PROVIDER_MODE PORT=$PORT (real)"
echo "[run_console] single process (--workers 1); console_api_base is fixed at 8765."
echo "[run_console] /health = liveness; /ready = own routes + local read-only B/M DB files."
echo "[run_console] /ready NEVER probes A/B upstreams; 503 on missing B/M DB files is expected."
echo "[run_console] shell outage does NOT affect A/B playout; NO DB file / NO migrate here."
echo "[run_console] Ctrl-C / SIGTERM for graceful stop (console + dyhub)."

if dyhub_listening; then
  echo "[run_console] dyhub already listening on $DYHUB_PORT; reuse it."
else
  echo "[run_console] starting dyhub on $DYHUB_PORT (log: $DYHUB_LOG)"
  bash "$ROOT/scripts/run_dyhub.sh" >>"$DYHUB_LOG" 2>&1 &
  DYHUB_PID=$!
  echo "[run_console] dyhub pid=$DYHUB_PID"
fi

"$PY" -m uvicorn console.shell:app --host 127.0.0.1 --port "$PORT" --workers 1 --log-level info &
UVICORN_PID=$!

set +e
wait "$UVICORN_PID"
status=$?
set -e
exit "$status"
