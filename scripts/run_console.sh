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
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"
PORT="${PORT:-8765}"

env_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["env"])' "$POLICY")"
mode_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["provider_mode"])' "$POLICY")"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo "[run_console] ABORT: env=$env_val provider_mode=$mode_val — GRAY/LIVE + real required." >&2
  exit 2
fi

export LIVEHUB_ENV="$env_val"
export PROVIDER_MODE=real
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

echo "[run_console] LIVEHUB_ENV=$LIVEHUB_ENV PROVIDER_MODE=$PROVIDER_MODE PORT=$PORT (real)"
echo "[run_console] single process (--workers 1); console_api_base is fixed at 8765."
echo "[run_console] /health = liveness; /ready = own routes + local read-only B/M DB files."
echo "[run_console] /ready NEVER probes A/B upstreams; 503 on missing B/M DB files is expected."
echo "[run_console] shell outage does NOT affect A/B playout; NO DB file / NO migrate here."
echo "[run_console] Ctrl-C / SIGTERM for graceful stop (foreground process)."
exec "$PY" -m uvicorn console.shell:app --host 127.0.0.1 --port "$PORT" --workers 1 --log-level info
