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

echo "[migrate] maintenance window acknowledged. Migrating A (001) then B (001 + 002) ..."
"$PY" - <<'PY'
import infra.db as db
from shared_core.policy_config import get as policy_get

# connect() replays the 5 per-connection PRAGMAs + WAL on every connection.
a_conn = db.connect("A")
a_applied = db.migrate(a_conn, lib="A")
print(f"[migrate] A 001_init.sql applied_now={a_applied} (False = idempotent replay)")
db.assert_schema(a_conn)
print(f"[migrate] A schema_version OK: {db.current_version(a_conn)} (expected {db.EXPECTED_SCHEMA_VERSION})")
a_conn.close()

b_path = str(policy_get("db_path_b", "data/broadcast_director_b.db"))
b_conn = db.connect("B", db_path=b_path)
b_applied = db.migrate(b_conn, lib="B")
print(f"[migrate] B 001_init.sql applied_now={b_applied} (False = idempotent replay)")
ss_applied = db.migrate(
    b_conn,
    script_path=db.SCENE_STRATEGY_SCRIPT,
    version=db.EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY,
    lib="B",
)
print(f"[migrate] B 002_scene_strategy.sql applied_now={ss_applied} (False = idempotent replay)")
db.assert_schema(b_conn, expected_version=db.EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY)
print(f"[migrate] B schema_version OK: {db.current_version(b_conn)} (expected {db.EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY})")
b_conn.close()
print("[migrate] A and B libraries ready. M library stays DDL-only.")
PY
echo "[migrate] OK — explicit migration, NOT a LIVE release approval."
