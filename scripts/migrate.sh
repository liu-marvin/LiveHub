#!/usr/bin/env bash
# EXPLICIT-ONLY A-library migration (001_init.sql) + schema_version gate.
# Runs ONLY inside a declared maintenance window. Startup NEVER migrates
# implicitly (db.assert_schema fail-fast on version mismatch).
#
# Usage:
#   MAINTENANCE_WINDOW=1 bash scripts/migrate.sh
# Without that variable the script REFUSES to run (explicit trigger required).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

env_val="${LIVEHUB_ENV:-$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["env"])' "$POLICY")}"
mode_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["provider_mode"])' "$POLICY")"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo "[migrate] ABORT: env=$env_val provider_mode=$mode_val — GRAY/LIVE + real required." >&2
  exit 2
fi
if [ "${MAINTENANCE_WINDOW:-0}" != "1" ]; then
  echo "[migrate] REFUSED: migration is a maintenance-window, EXPLICIT trigger only." >&2
  echo "[migrate] Re-run with: MAINTENANCE_WINDOW=1 bash scripts/migrate.sh" >&2
  echo "[migrate] (Never run during live production; WAL is on — do NOT 'cp *.db'.)" >&2
  exit 3
fi

echo "[migrate] maintenance window acknowledged. Connecting to A library only ..."
"$PY" - <<'PY'
import infra.db as db

# connect() replays the 5 per-connection PRAGMAs + WAL on every connection.
conn = db.connect("A")
applied = db.migrate(conn, lib="A")  # BEGIN IMMEDIATE wraps DDL + schema_version
print(f"[migrate] 001_init.sql applied_now={applied} (False = idempotent replay, zero writes)")
db.assert_schema(conn)               # mismatch -> fail fast, refuse to start
print(f"[migrate] schema_version OK: {db.current_version(conn)} (expected {db.EXPECTED_SCHEMA_VERSION})")
conn.close()
print("[migrate] A library ready. B/M libraries stay DDL-only, NOT connected (D-4).")
PY
echo "[migrate] OK — explicit migration, NOT a LIVE release approval."
