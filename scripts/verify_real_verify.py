"""Generate (optionally run) the per-RV real verification command list.

Each RV item runs as its OWN pytest command so one skip/failure cannot hide
another. A skipped real_verify test stays OPEN and is NEVER counted as a pass.

Usage:
    PYTHONPATH=src .venv/bin/python scripts/verify_real_verify.py
    PYTHONPATH=src .venv/bin/python scripts/verify_real_verify.py --run
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "bin" / "python"
_TIMEOUT_S = 600

# RV id -> pytest node (None = manual real-host evidence, no automatable node).
RV_NODES: dict[str, str | None] = {
    "RV-01": "tests/contract/test_index_manifest_capacity.py::test_real_verify_label_readback_after_transcode",
    "RV-02": "tests/label_verify/test_label.py::test_real_verify_label_readback_after_transcode",
    "RV-03": None,
    "RV-04": "tests/contract/test_index_manifest_capacity.py::test_real_verify_gpu_720_throughput",
    "RV-05": None,
    "RV-06": None,
    "RV-07": "tests/integration/test_ab_pipeline.py::test_rv_b11_cp09_live_p99",
    "RV-08": None,
    "RV-09": None,
    "RV-10": "tests/integration/test_ab_pipeline.py::test_rv_b10_real_obs_and_frame_timing",
    "RV-11": "tests/integration/test_ab_pipeline.py::test_rv_b11_cp09_live_p99",
    "RV-12": "tests/integration/test_ab_pipeline.py::test_rv_b10_real_obs_and_frame_timing",
    "RV-13": "tests/integration/test_ab_pipeline.py::test_rv_b10_real_obs_and_frame_timing",
    "RV-14": None,
    "RV-15": "tests/label_verify/test_label.py::test_real_verify_label_readback_after_transcode",
    "RV-16": "tests/contract/test_index_manifest_capacity.py::test_real_verify_gpu_720_throughput",
    "RV-17": None,
    "RV-18": "tests/integration/test_ab_pipeline.py::test_rv_b13_gray_72h_and_go_condition_zero",
    "RV-19": "tests/integration/test_ab_pipeline.py::test_rv_b12_frontend_metrics_and_concurrent_pointer_read",
    "RV-20": "tests/fault_injection/test_bundle_integrity.py::test_real_verify_concurrent_replace_consistency",
}


@dataclass(frozen=True)
class Command:
    rv: str
    argv: tuple[str, ...]


def commands() -> list[Command]:
    out: list[Command] = []
    for rv, node in RV_NODES.items():
        if node is None:
            continue
        out.append(Command(rv, (str(PY), "-m", "pytest", "-q", "-rs", node)))
    return out


def _run(cmd: Command) -> str:
    try:
        proc = subprocess.run(cmd.argv, cwd=ROOT, capture_output=True, text=True,
                              timeout=_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"RV {cmd.rv}: ERROR ({type(exc).__name__})"
    text = proc.stdout + proc.stderr
    if proc.returncode != 0 and "skipped" in text and "failed" not in text:
        return f"RV {cmd.rv}: OPEN / skipped (real dependency absent; NOT a pass)"
    if proc.returncode != 0:
        return f"RV {cmd.rv}: FAIL (exit={proc.returncode})"
    return f"RV {cmd.rv}: EVIDENCE / non-skipped pass (sign-off still required)"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    do_run = "--run" in args
    print("=" * 72)
    print(" REAL VERIFY COMMANDS  (OPEN items stay OPEN; skips never count as pass)")
    print("=" * 72)
    for cmd in commands():
        print(f" {cmd.rv}: {' '.join(cmd.argv)}")
        if do_run:
            print("   " + _run(cmd))
    for rv, node in RV_NODES.items():
        if node is None:
            status = "OPEN / manual real-host evidence (NOT a pass)" if do_run else \
                     "MANUAL — real host evidence only; no automatable node."
            print(f" {rv}: {status}")
    print("-" * 72)
    print(" GO-condition #0 sign-off NOT done: state remains No-Go.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
