-- 002_scene_strategy.sql — B library only: scene / strategy / generation_job
-- Design source: docs/scene_strategy_management/{00,02,03,05}
-- Library tags: -- @LIB B (this migration runs on B only)
-- Idempotent: every statement uses IF NOT EXISTS; db.py wraps in BEGIN IMMEDIATE.
-- NEVER edit after first apply; add 003_*.sql instead.

CREATE TABLE IF NOT EXISTS scene (scene_key TEXT PRIMARY KEY CHECK(length(scene_key)>0), label TEXT NOT NULL CHECK(length(label)>0), bundle_version TEXT, event_library TEXT, definition_json TEXT NOT NULL, checksum TEXT NOT NULL CHECK(length(checksum)=64), status TEXT NOT NULL CHECK(status IN('DRAFT','PUBLISHED','DISABLED')), enabled_strategy_id TEXT, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL); -- @LIB B
CREATE TABLE IF NOT EXISTS strategy (strategy_id TEXT PRIMARY KEY, scene_key TEXT NOT NULL REFERENCES scene(scene_key), version TEXT NOT NULL, api_version TEXT NOT NULL, type TEXT NOT NULL, definition_json TEXT NOT NULL, checksum TEXT NOT NULL CHECK(length(checksum)=64), status TEXT NOT NULL CHECK(status IN('DRAFT','READY','ENABLED','DISABLED','ARCHIVED')), system_owned INTEGER NOT NULL DEFAULT 0 CHECK(system_owned IN(0,1)), validation_json TEXT, created_by TEXT NOT NULL, created_at_ms INTEGER NOT NULL, enabled_at_ms INTEGER, UNIQUE(scene_key,version,checksum)); -- @LIB B
CREATE UNIQUE INDEX IF NOT EXISTS ux_strategy_enabled_per_scene ON strategy(scene_key) WHERE status='ENABLED'; -- @LIB B
CREATE INDEX IF NOT EXISTS ix_strategy_scene_status ON strategy(scene_key,status); -- @LIB B
CREATE TABLE IF NOT EXISTS generation_job (job_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, scene_key TEXT, description TEXT NOT NULL CHECK(length(description) BETWEEN 1 AND 2000), status TEXT NOT NULL CHECK(status IN('QUEUED','GENERATING','VALIDATING','READY','FAILED')), draft_strategy_id TEXT, validation_json TEXT, error_json TEXT, elapsed_ms INTEGER, token_usage_json TEXT, created_by TEXT NOT NULL, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL); -- @LIB B
