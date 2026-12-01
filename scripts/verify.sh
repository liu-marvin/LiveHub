#!/usr/bin/env bash
# One-shot REAL verification gate (no running server, no port).
#   [1] guard_all.py  ->  [2] pytest (full suite)  ->  [3] in-process /health + /ready
#   -> [4] smoke_pipeline.py (real pipeline; skips when backends unconfigured)
#   -> [5] smoke_pause_gate.py (V15 pause/resume gate, D-25)
#   -> [6] smoke_ab_pipeline.py (A->B end-to-end; skips when backends unconfigured)
#   -> [7] console + B contract tests (QA-owned, mounted only)
# Usage: bash scripts/verify.sh [COUNT]     (COUNT default 20)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
POLICY="$ROOT/config/policy_config.yaml"
COUNT="${1:-20}"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

env_val="${LIVEHUB_ENV:-$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["env"])' "$POLICY")}"
mode_val="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["provider_mode"])' "$POLICY")"
if { [ "$env_val" != "GRAY" ] && [ "$env_val" != "LIVE" ]; } || [ "$mode_val" != "real" ]; then
  echo "[verify] ABORT: env=$env_val provider_mode=$mode_val — GRAY/LIVE + real required." >&2
  exit 2
fi
export LIVEHUB_ENV="$env_val" PROVIDER_MODE=real

echo "======================================================================"
echo " ONE-SHOT VERIFY (System A + B + console — REAL PROVIDERS)"
echo "======================================================================"

echo; echo ">>> [1/7] static architecture guards (7 + violation self-test)"
"$PY" scripts/guard_all.py

echo; echo ">>> [2/7] pytest (full suite = G3 engineering merge gate)"
pytest_tmp="$(mktemp -d "${TMPDIR:-/tmp}/cf-verify-pytest-XXXXXX")"
"$PY" -m pytest -q --basetemp="$pytest_tmp"

echo; echo ">>> [3/7] in-process /health + /ready (temp A DB, no server)"
"$PY" - <<'PY'
import tempfile
from pathlib import Path

import infra.db as db
from content_factory.api import AppState, create_app
from content_factory.providers.registry import bind
from fastapi.testclient import TestClient
from infra.timebase import FakeClock
from shared_core.ref_data_registry import load_registry
from shared_core.unified_spec import get_spec

tmp = Path(tempfile.mkdtemp(prefix="cf-verify-health-"))
conn = db.setup("A", db_path=tmp / "a.db")
state = AppState(conn, load_registry(), bind("real"), get_spec("bake"),
                 tmp / "bundles", clock=FakeClock())
app = create_app(state)
with TestClient(app) as c:
    h = c.get("/health")
    r = c.get("/ready")
    assert h.status_code == 200 and h.json()["code"] == 0, f"/health failed: {h.text}"
    assert r.status_code == 200 and r.json()["code"] == 0, f"/ready failed: {r.text}"
    print(f"[verify] /health -> 200 code=0 env={h.json()['data']['env']}")
    print(f"[verify] /ready  -> 200 code=0 checks={r.json()['data']}")
conn.close()
PY

echo; echo ">>> [4/7] REAL pipeline: ${COUNT} clips DRAFT->PUBLISHED + verify_bundle + CHECKSUMS"
"$PY" scripts/smoke_pipeline.py --count "$COUNT"

echo; echo ">>> [5/7] V15 auto-publish pause/resume gate (D-25)"
"$PY" scripts/smoke_pause_gate.py

echo; echo ">>> [6/7] A->B end-to-end REAL smoke"
"$PY" scripts/smoke_ab_pipeline.py

echo; echo ">>> [7/7] console + B contract smoke"
PYTHONPATH=src "$PY" -m pytest -q \
  tests/unit/test_console_contract.py tests/unit/test_b_api_contract.py \
  --basetemp="$(mktemp -d "${TMPDIR:-/tmp}/cf-verify-contract-XXXXXX")"

echo; echo "----------------------------------------------------------------------"
echo " VERIFY OK (real development gate)."
echo " Skipped sub-checks (if any) were explicit real-dependency skips, NOT passes."
echo " NOT a LIVE release approval: Go-condition #0 sign-off still required."
echo " Production labels are real XMP; pre-refactor sidecar bundles are historical only."
echo "----------------------------------------------------------------------"
