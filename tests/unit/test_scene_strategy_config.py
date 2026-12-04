"""场景策略插件化安装配置前置条件测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import infra.db as db
from infra import startup_check
from shared_core.policy_config import load_policy

ROOT = Path(__file__).resolve().parents[2]
ENV_SCHEMA = ROOT / "config" / "env.schema.json"
DEFAULT_CONFIG = ROOT / "config" / "policy_config.yaml"


def test_policy_llm_parameters_have_safe_defaults() -> None:
    policy = load_policy()
    assert policy["llm_generation_enabled"] is False
    assert policy["llm_model"] == ""
    assert policy["llm_timeout_s"] == 20
    assert policy["llm_max_retries"] == 2


def test_env_schema_declares_llm_variables_without_values() -> None:
    schema = json.loads(ENV_SCHEMA.read_text(encoding="utf-8"))
    names = {str(item["name"]): item for item in schema["variables"]}
    for name in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_API_KEY_FILE"):
        assert name in names
        assert "value" not in names[name]
    groups = {str(item["id"]): item for item in schema["any_of"]}
    assert groups["LLM_CREDENTIAL"]["required_if_policy"] == "llm_generation_enabled"


def test_enabled_llm_fails_loud_without_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_API_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    policy = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    policy["llm_generation_enabled"] = True
    config_path = tmp_path / "policy.json"
    config_path.write_text(json.dumps(policy), encoding="utf-8")

    result = startup_check.verify_real_environment(
        config_path=str(config_path), schema_path=str(ENV_SCHEMA)
    )
    assert result.ok is False
    assert {"LLM_BASE_URL", "LLM_MODEL", "LLM_CREDENTIAL"} <= set(result.missing)
    for status in result.detail.values():
        assert status in {"configured", "missing", "unset", "invalid_format", "not_required", "invalid"}


def test_scene_strategy_migration_is_idempotent(tmp_path: Path) -> None:
    conn = db.connect("B", db_path=tmp_path / "b.db")
    try:
        first_001 = db.migrate(conn, lib="B")
        first_002 = db.migrate(
            conn,
            script_path=db.SCENE_STRATEGY_SCRIPT,
            version=db.EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY,
            lib="B",
        )
        db.assert_schema(conn, expected_version=db.EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY)
        replay_002 = db.migrate(
            conn,
            script_path=db.SCENE_STRATEGY_SCRIPT,
            version=db.EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY,
            lib="B",
        )
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert first_001 is True
        assert first_002 is True
        assert replay_002 is False
        assert db.current_version(conn) == "002"
        assert {"scene", "strategy", "generation_job"} <= tables
    finally:
        conn.close()
