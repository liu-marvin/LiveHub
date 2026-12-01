#!/usr/bin/env bash
# Rollback action: atomically point ACTIVE back to a previously-built, verified
# bundle version. Uses bundle_builder.rollback()'s exact semantics (verify
# target -> tmp+fsync -> read-copy-verify -> ONE os.replace) and re-validates.
#
# NEVER hand-edits active_bundle.json, NEVER deletes old versions (7-day
# retention / ref_count>0), NEVER rolls back the FS media.
#
# Usage:
#   bash scripts/rollback_active.sh --show              # preview: list candidates
#   bash scripts/rollback_active.sh <version> --yes     # execute one os.replace
#   bash scripts/rollback_active.sh --yes               # target = active.prev_version
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

env_val="${LIVEHUB_ENV:-$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["env"])' "$POLICY")}"
mode_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["provider_mode"])' "$POLICY")"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo "[rollback] ABORT: env=$env_val provider_mode=$mode_val — GRAY/LIVE + real required." >&2
  exit 2
fi
export LIVEHUB_ENV="$env_val" PROVIDER_MODE=real

TARGET=""
DO_IT=0
SHOW=0
for arg in "$@"; do
  case "$arg" in
    --yes) DO_IT=1 ;;
    --show) SHOW=1 ;;
    -*) echo "[rollback] unknown flag: $arg" >&2; exit 4 ;;
    *) TARGET="$arg" ;;
  esac
done

echo "======================================================================"
echo " ACTIVE ROLLBACK (System A / V2.0 — REAL RUNTIME)"
echo "======================================================================"

if [ "$SHOW" = "1" ]; then
  "$PY" - <<'PY'
import json
from pathlib import Path
from shared_core.policy_config import get
b = Path(str(get("bundles_dir", "bundles")))
if not b.is_absolute():
    b = Path.cwd() / b
a = b / "active_bundle.json"
if a.exists():
    d = json.loads(a.read_text(encoding="utf-8"))
    print(f"[rollback] ACTIVE now : {d['bundle_version']}  prev={d.get('prev_version')}")
else:
    print("[rollback] no ACTIVE pointer yet")
vers = sorted(p.name for p in b.iterdir() if p.is_dir() and not p.name.startswith("."))
print(f"[rollback] candidates  : {vers}")
PY
  exit 0
fi

if [ "$DO_IT" != "1" ]; then
  echo "[rollback] PREVIEW only (no changes). Add --yes to execute ONE os.replace." >&2
  echo "[rollback]   bash scripts/rollback_active.sh <version> --yes" >&2
  echo "[rollback]   bash scripts/rollback_active.sh --yes   (target = active.prev_version)" >&2
  exit 0
fi

TARGET_ARG="$TARGET" "$PY" - <<'PY'
import json
import os
from pathlib import Path

from content_factory import bundle_builder
import infra.db as db
from infra.timebase import wall_ms
from shared_core.policy_config import get

bundles = Path(str(get("bundles_dir", "bundles")))
if not bundles.is_absolute():
    bundles = Path.cwd() / bundles
active_path = bundles / "active_bundle.json"
if not active_path.exists():
    raise SystemExit("[rollback] ABORT: no ACTIVE pointer to roll back")

active = json.loads(active_path.read_text(encoding="utf-8"))
target = os.environ.get("TARGET_ARG", "").strip() or active.get("prev_version")
if not target:
    raise SystemExit("[rollback] ABORT: no target version and ACTIVE.prev_version is empty")
if target == active["bundle_version"]:
    raise SystemExit(f"[rollback] ABORT: target {target} is already ACTIVE")

target_dir = bundles / target
if not target_dir.is_dir():
    raise SystemExit(f"[rollback] ABORT: target bundle dir missing: {target_dir}")

# Pre-validate: identical verdict to verify_bundle_dir() used by B-side importer.
pre = bundle_builder.verify_bundle_dir(target_dir)
if not pre.ok:
    raise SystemExit(f"[rollback] ABORT: target bundle failed verification: {pre.reason}")

conn = db.connect("A")  # no implicit migration; FS is authoritative
try:
    payload = bundle_builder.rollback(conn, str(target), bundles, wall_ms())
finally:
    conn.close()

# Post-validate: pointer now points to target, target still verifies.
after = json.loads(active_path.read_text(encoding="utf-8"))
assert after["bundle_version"] == target, "ACTIVE did not switch to target"
post = bundle_builder.verify_bundle_dir(bundles / target)
assert post.ok, f"post-rollback verify failed: {post.reason}"
print(f"[rollback] OK: ACTIVE {active['bundle_version']} -> {target} (prev now {after.get('prev_version')})")
print("[rollback] old versions retained (7d / ref_count>0); no media bytes touched.")
PY
