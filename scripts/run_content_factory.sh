#!/usr/bin/env bash
# Start the System A web process (port 8767) in FOREGROUND, real providers only.
# - env / provider_mode are server-written; never taken from a client.
# - refuses to start unless config is GRAY/LIVE with provider_mode=real.
# - missing real backend configuration is a hard fail, never a fake-success run.
# - never starts B (8766) or console (8765).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"
PORT="${PORT:-8767}"

env_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["env"])' "$POLICY")"
mode_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["provider_mode"])' "$POLICY")"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo "[run_content_factory] ABORT: env=$env_val provider_mode=$mode_val — GRAY/LIVE + real required." >&2
  exit 2
fi

missing=()
for var in MING_TTS_GGUF FLASHHEAD_MODEL_DIR FLASHHEAD_RUNNER EXIFTOOL_BIN LIVEHUB_BENCH_JSON; do
  [ -n "${!var:-}" ] || missing+=("$var")
done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "[run_content_factory] ABORT: real backends unconfigured: ${missing[*]} (no fallback, no fake success)." >&2
  exit 3
fi

export LIVEHUB_ENV="$env_val"
export PROVIDER_MODE=real
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

echo "[run_content_factory] LIVEHUB_ENV=$LIVEHUB_ENV PROVIDER_MODE=$PROVIDER_MODE PORT=$PORT (real providers)"
echo "[run_content_factory] /health = liveness; /ready = readiness (503 if any probe false)"
echo "[run_content_factory] lifespan: db.setup+migrate+assert_schema -> registry.bind -> ready=True"
echo "[run_content_factory] Ctrl-C / SIGTERM for graceful stop (see scripts/stop_a.sh)."
exec "$PY" -m uvicorn content_factory.api:app --host 127.0.0.1 --port "$PORT" --log-level info
