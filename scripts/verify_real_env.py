"""CLI entry for the real-dependency startup gate.

Usage:
    PYTHONPATH=src .venv/bin/python scripts/verify_real_env.py

Exit 0 only when every real dependency is configured; 2 on unreadable input;
3 on missing/invalid dependencies. Never prints configured values.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "src"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from infra.startup_check import verify_real_environment  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    config_path = args[0] if args else None
    print("=" * 72)
    print(" REAL STARTUP GATE (no dry-run; values never echoed)")
    print("=" * 72)
    try:
        result = verify_real_environment(config_path=config_path)
    except (OSError, ValueError) as exc:
        print(f"STARTUP ERROR: cannot read startup contract: {exc}", file=sys.stderr)
        return 2
    for name, status in result.detail.items():
        print(f"  {name}: {status}")
    if result.ok:
        print("RESULT: PASS — real dependencies configured; LIVE sign-off still required.")
        return 0
    print("RESULT: FAIL — missing/invalid: " + ", ".join(result.missing), file=sys.stderr)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
