#!/usr/bin/env bash
# Bootstrap the local dev environment for REAL providers.
# - creates/reuses .venv (Python 3.13)
# - installs base+web+worker+dev (real backend packages come from gpu.txt on host)
# - verifies ffmpeg/ffprobe and reports missing real backend configuration
# Real backends must be configured on the host; no fake-success installation.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"

echo "[bootstrap] project root: $ROOT"

if [ ! -x "$PY" ]; then
  echo "[bootstrap] creating .venv ..."
  python3 -m venv .venv
fi
echo "[bootstrap] python: $("$PY" --version 2>&1)"

echo "[bootstrap] installing pinned deps (base+web+worker+dev) ..."
"$PY" -m pip install --upgrade pip >/dev/null
"$PY" -m pip install \
  -r requirements/base.txt \
  -r requirements/web.txt \
  -r requirements/worker.txt \
  -r requirements/dev.txt

# config/*.yaml is the JSON subset of YAML 1.2 (D-12): read with json.load.
env_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["env"])' "$POLICY")"
mode_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["provider_mode"])' "$POLICY")"
echo "[bootstrap] config env=$env_val provider_mode=$mode_val"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo "[bootstrap] ABORT: config must be GRAY/LIVE + real." >&2
  exit 2
fi

for bin in ffmpeg ffprobe; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "[bootstrap] ABORT: $bin not found (Homebrew: brew install ffmpeg)." >&2
    exit 3
  fi
done
echo "[bootstrap] ffmpeg : $(ffmpeg -version | head -1)"
echo "[bootstrap] ffprobe: $(ffprobe -version | head -1)"

missing=()
for var in MING_TTS_GGUF FLASHHEAD_MODEL_DIR FLASHHEAD_RUNNER EXIFTOOL_BIN LIVEHUB_BENCH_JSON; do
  if [ -n "${!var:-}" ]; then echo "[bootstrap] $var : CONFIGURED"; else echo "[bootstrap] $var : MISSING"; missing+=("$var"); fi
done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "[bootstrap] SKIP real-backend sign-off: ${missing[*]} (no fake success)." >&2
fi
echo "[bootstrap] OK (install done; real backend runtime checks still required)"
