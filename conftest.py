"""Pytest bootstrap: put src/ on sys.path so `shared_core` / `content_factory`
/ `infra` are importable without an editable install.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
os.environ.setdefault("PYTHONPATH", str(SRC))
