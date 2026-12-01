#!/usr/bin/env bash
# Print the REAL environment snapshot. Purely read-only: never starts a
# process, never writes a DB, never contacts any platform.
# Checks: env/provider gate, provider backends, ports, ffmpeg/ffprobe, A DB path,
# bundles dir. Missing real dependencies are reported and abort (no fake green).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"

cfg() {
  "$PY" -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get(sys.argv[2],""))' "$POLICY" "$1"
}

echo "======================================================================"
echo " ENV SNAPSHOT  (System A / V2.0 — REAL PROVIDERS)"
echo "======================================================================"
echo " project root        : $ROOT"
echo " ENV                 : $(cfg env)   (allowed: GRAY/LIVE; LIVEHUB_ENV overrides)"
echo " PROVIDER_MODE       : $(cfg provider_mode)  (real only; no fallback)"
echo " PROVIDER_FALLBACK   : $(cfg provider_fallback)  (false = halt on real-unavailable)"
echo " PROVIDER_OVERRIDES  : $(cfg provider_overrides)"
echo " ROOM_ID             : $(cfg room_id)"
echo " CRON_EXPR           : $(cfg cron_expr)"
echo " PAUSE_THRESHOLD (N) : $(cfg auto_publish_pause_threshold)   (D-15: N=3)"
echo " WINDOW_HOURS        : $(cfg production_window_hours)   (window_floor_ms)"
echo " RETENTION_DAYS      : $(cfg active_bundle_retention_days)"
echo " BACKEND_A_URL       : $(cfg backend_a_url)"
echo " CONSOLE_API_BASE    : $(cfg console_api_base)"
echo " DB_PATH (A)         : $(cfg db_path)"
echo " BUNDLES_DIR         : $(cfg bundles_dir)"
echo " LABEL_CARRIER       : $(cfg label_carrier)  (production requires xmp)"
echo "----------------------------------------------------------------------"

env_val="${LIVEHUB_ENV:-$(cfg env)}"
mode_val="$(cfg provider_mode)"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo " RESULT: ABORT — env=$env_val provider_mode=$mode_val; GRAY/LIVE + real required." >&2
  exit 2
fi

missing=()
for var in MING_TTS_GGUF FLASHHEAD_MODEL_DIR FLASHHEAD_RUNNER EXIFTOOL_BIN LIVEHUB_BENCH_JSON; do
  if [ -n "${!var:-}" ]; then
    echo " $var : CONFIGURED"
  else
    echo " $var : MISSING"
    missing+=("$var")
  fi
done
if [ "${#missing[@]}" -gt 0 ]; then
  echo " RESULT: ABORT — real backends unconfigured: ${missing[*]} (no fallback)." >&2
  exit 3
fi

for bin in ffmpeg ffprobe; do
  if command -v "$bin" >/dev/null 2>&1; then
    echo " $bin : PRESENT ($("$bin" -version | head -1))"
  else
    echo " $bin : MISSING (real ffmpeg anchor unavailable)"
    missing+=("$bin")
  fi
done
python_ver="$("$PY" --version 2>&1 || echo 'venv missing')"
echo " python : $python_ver"

db_rel="$(cfg db_path)"
db_abs="$ROOT/$db_rel"
if [ -f "$db_abs" ]; then
  echo " A DB  : present ($db_rel)"
else
  echo " A DB  : not yet created ($db_rel) — run scripts/migrate.sh explicitly"
fi
bundles_abs="$ROOT/$(cfg bundles_dir)"
if [ -f "$bundles_abs/active_bundle.json" ]; then
  echo " ACTIVE: present ($("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["bundle_version"])' "$bundles_abs/active_bundle.json"))"
else
  echo " ACTIVE: none yet"
fi

echo "----------------------------------------------------------------------"
if [ "${#missing[@]}" -gt 0 ]; then
  echo " STATUS: NO-GO — missing real dependencies: ${missing[*]}."
  exit 3
fi
echo " STATUS: real environment ready; LIVE release still requires separate sign-off."
echo "======================================================================"
