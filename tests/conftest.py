"""Pytest fixtures for the B-side / console acceptance suite.

Real A-side production needs the real TTS/render/label/bench backends, so the
session fixture skips explicitly when they are not configured. B/M libraries
are fresh for every test and the ACTIVE pointer can never leak between tests.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests import ab_support as S  # noqa: E402
from tests.real_deps import require_real_backends  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def ab_template() -> Iterator[S.AbTemplate]:
    require_real_backends()
    template = S.build_a_template(batch_count=2, clips_per_batch=2)
    try:
        yield template
    finally:
        S.cleanup_template(template)


@pytest.fixture
def ab_env(ab_template: S.AbTemplate) -> Iterator[S.AbEnv]:
    env = S.make_env(ab_template)
    try:
        yield env
    finally:
        S.cleanup(env)


@pytest.fixture
def b_client(ab_env: S.AbEnv) -> Iterator[tuple[FastAPI, TestClient]]:
    with S.open_b_client(ab_env.state) as pair:
        yield pair
