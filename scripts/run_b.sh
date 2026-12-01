#!/usr/bin/env bash
# Start System B clip director (port 8766) in FOREGROUND, real providers only.
# - env / provider_mode are server-written; never taken from a client.
# - refuses to start unless config is GRAY/LIVE with provider_mode=real.
# - SINGLE PROCESS ONLY (--workers 1): B state machine, scheduler queue and
#   ComplianceGate are in-process singletons; replicas would split state.
# - OBS is contacted for real via OBS_WS_HOST for scene control and pushing;
#   without OBS_WS_HOST the call fails loudly with ObsUnavailable.
# - Streaming is done by OBS: configure RTMP server/key in OBS Settings > Stream.
#   Without an OBS stream service, play() is refused.
# - The console shell (8765) is a separate operations-face process.
# - The launcher creates NO business DB file and runs NO migrate.
# - Loads $ROOT/.env automatically so OBS credentials never go missing on
#   restart; externally injected values still take precedence.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -f "$ROOT/.env" ]; then
  # Preserve values already injected by the caller (launchd/supervisor).
  # Save "KEY=VALUE" pairs before sourcing, restore afterwards.
  _preserved=()
  for _key in OBS_WS_HOST OBS_WS_PORT OBS_WS_PASSWORD LIVEHUB_ENV; do
    if [ -n "${!_key+x}" ]; then
      _preserved+=("$_key=${!_key}")
    fi
  done
  set -a
  # shellcheck disable=SC1091
  . "$ROOT/.env"
  set +a
  if [ "${#_preserved[@]}" -gt 0 ]; then
    for _pair in "${_preserved[@]}"; do
      export "$_pair"
    done
  fi
  unset _key _pair _preserved
fi

PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"
PORT="${PORT:-8766}"

env_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["env"])' "$POLICY")"
mode_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["provider_mode"])' "$POLICY")"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo "[run_b] ABORT: env=$env_val provider_mode=$mode_val — GRAY/LIVE + real required." >&2
  exit 2
fi

export LIVEHUB_ENV="$env_val"
export PROVIDER_MODE=real
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

echo "[run_b] LIVEHUB_ENV=$LIVEHUB_ENV PROVIDER_MODE=$PROVIDER_MODE PORT=$PORT (real)"
echo "[run_b] single process (--workers 1): B state machine / queue are in-process singletons."
echo "[run_b] OBS: $([ -n "${OBS_WS_HOST:-}" ] && echo configured || echo 'unconfigured (ObsUnavailable on brake path)')"
echo "[run_b] RTMP: configure server/key in OBS Settings > Stream before play()"
echo "[run_b] /health = liveness; /ready = readiness (503 if any probe false)."
echo "[run_b] lifespan: build_default_state -> db.setup('B', db_path_b) -> assert_schema -> ready=True."
echo "[run_b] Ctrl-C / SIGTERM for graceful stop (see scripts/stop_b.sh)."
exec "$PY" -m uvicorn broadcast_director.api:app --host 127.0.0.1 --port "$PORT" --workers 1 --log-level info
