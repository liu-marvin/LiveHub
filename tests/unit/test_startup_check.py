"""Startup gate: fail-loud and value-safe contract tests."""
from __future__ import annotations

import json

import pytest

from infra import startup_check as SC


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    schema = json.loads((SC._ROOT / "config" / "env.schema.json").read_text(encoding="utf-8"))
    for spec in schema["variables"]:
        monkeypatch.delenv(spec["name"], raising=False)


def _configure(monkeypatch: pytest.MonkeyPatch, env: str = "GRAY") -> None:
    monkeypatch.setenv("LIVEHUB_ENV", env)
    for name in ("MING_TTS_GGUF", "FLASHHEAD_MODEL_DIR", "FLASHHEAD_RUNNER",
                 "EXIFTOOL_BIN", "LIVEHUB_BENCH_JSON"):
        monkeypatch.setenv(name, "configured-value")
    monkeypatch.setenv("OBS_WS_HOST", "configured-host")
    monkeypatch.setenv("OBS_WS_PASSWORD", "configured-secret")
    monkeypatch.setenv("HEALTHCHECKS_URL", "https://example.invalid/ping")


def test_missing_real_dependencies_fail_loud(clean_env: None) -> None:
    result = SC.verify_real_environment()
    assert result.ok is False
    assert "MING_TTS_GGUF" in result.missing
    assert "OBS_WS_HOST" in result.missing
    assert "ALERT_TARGET" in result.missing


def test_configured_environment_passes(clean_env: None,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch)
    result = SC.verify_real_environment()
    assert result.ok is True, result.missing
    assert result.missing == ()


def test_live_requires_obs_stream_service_not_env_url(
    clean_env: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RTMP 凭证不在项目环境里；LIVE 只需 OBS WS 配置齐全。"""
    _configure(monkeypatch, env="LIVE")
    assert SC.verify_real_environment().ok is True


def test_detail_never_echoes_configured_value(clean_env: None,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = "super-secret-token-DO-NOT-ECHO"
    _configure(monkeypatch)
    monkeypatch.setenv("OBS_WS_PASSWORD", sentinel)
    result = SC.verify_real_environment()
    assert sentinel not in json.dumps(result.detail)
    assert result.detail["OBS_WS_PASSWORD"] == "configured"


def test_invalid_url_is_rejected(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch)
    monkeypatch.setenv("HEALTHCHECKS_URL", "not-a-url")
    result = SC.verify_real_environment()
    assert "HEALTHCHECKS_URL" in result.missing
    assert result.detail["HEALTHCHECKS_URL"] == "invalid_format"
