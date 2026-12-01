"""Run all seven static architecture guards (CLI entry, CI step 5).

Usage:
    PYTHONPATH=src .venv/bin/python scripts/guard_all.py
    PYTHONPATH=src .venv/bin/python scripts/guard_all.py --self-test-only

Exit code 0 iff the compliant repo passes ALL guards AND (unless disabled)
every deliberately-illegal violation sample was detected. Any violation or any
un-detected sample -> exit 1 (CI FAIL). Zero third-party imports.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.guard import ast_guards as G  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    self_test_only = "--self-test-only" in argv
    ok = True

    print("=" * 72)
    print("STATIC ARCHITECTURE GUARDS  (System A / V2.0 DRY-RUN)")
    print(f"project root: {ROOT}")
    print("=" * 72)

    if not self_test_only:
        print("\n[1/2] Compliant repository — all 7 guards must PASS (empty):")
        for gid in G.GUARD_IDS:
            violations = G.check_guard(gid, ROOT)
            if violations:
                ok = False
                print(f"  FAIL  {gid}  {G.GUARD_LABELS[gid]}")
                for v in violations:
                    print(f"          - {v}")
            else:
                print(f"  PASS  {gid}  {G.GUARD_LABELS[gid]}")

    print("\n[2/2] Anti-false-green self-test — each violation sample must be DETECTED:")
    result = G.self_test()
    for gid in G.GUARD_IDS:
        detected = result.get(gid, False)
        if not detected:
            ok = False
        print(f"  {'DETECTED' if detected else 'MISSED  '}  {gid}  violation sample")

    print("\n" + "-" * 72)
    print("RESULT: " + ("ALL PASS" if ok else "FAIL"))
    print("-" * 72)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
