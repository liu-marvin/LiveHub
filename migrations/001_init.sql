-- 001_init.sql — System A/B V2.0 schema (21 tables)
-- Frozen baseline: 系统AB_设计基线V2 §8.1 / 实施版 V1.2 §4
-- Library tags: -- @LIB A | B | M | ALL
--   A   = A production DB only (this round: instantiated)
--   B   = B broadcast DB only (this round: DDL kept, NOT connected)
--   M   = monitor DB only      (this round: DDL kept, NOT connected)
--   ALL = one independent copy in each of the three DBs
-- Statements WITHOUT a tag (PRAGMA / comments) run on every library.
-- Idempotent: every statement uses IF NOT EXISTS; db.py wraps in BEGIN IMMEDIATE.
-- NEVER edit this file after first apply; add 002_*.sql instead.

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;
PRAGMA synchronous=NORMAL;
PRAGMA wal_autocheckpoint=1000;
PRAGMA temp_store=MEMORY;

-- ---------------------------------------------------------------------------
-- B library: runtime state / policy / playback (kept as DDL this round)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS policy_config (config_key TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>=1), room_id TEXT NOT NULL, value_json TEXT NOT NULL, provider_mode TEXT NOT NULL DEFAULT 'real' CHECK(provider_mode='real'), provider_overrides_json TEXT NOT NULL DEFAULT '{}', effective_at_ms INTEGER NOT NULL, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL, PRIMARY KEY(config_key,version,room_id)); -- @LIB B
CREATE TABLE IF NOT EXISTS session_state (room_id TEXT NOT NULL, session_id TEXT NOT NULL, session_key TEXT NOT NULL, state_json TEXT NOT NULL DEFAULT '{}', last_event_at_ms INTEGER NOT NULL, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL, PRIMARY KEY(room_id,session_id,session_key)); -- @LIB B
CREATE TABLE IF NOT EXISTS cooldown_state (room_id TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN('user','clip','topic')), subject TEXT NOT NULL, last_play_at_ms INTEGER, min_replay_interval_ms INTEGER NOT NULL DEFAULT 0 CHECK(min_replay_interval_ms>=0), created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL, PRIMARY KEY(room_id,scope,subject)); -- @LIB B
CREATE TABLE IF NOT EXISTS clip_policy (clip_id TEXT PRIMARY KEY, weight REAL NOT NULL DEFAULT 1.0 CHECK(weight>=0), priority INTEGER NOT NULL DEFAULT 0, cooldown_ms INTEGER NOT NULL DEFAULT 0 CHECK(cooldown_ms>=0), min_replay_interval_ms INTEGER NOT NULL DEFAULT 0, retired_at_ms INTEGER, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL); -- @LIB B
CREATE TABLE IF NOT EXISTS broadcast_event (idem_key TEXT PRIMARY KEY, source TEXT NOT NULL CHECK(length(source)>0), upstream_event_id TEXT, event_id TEXT, user_hash TEXT, text_redacted TEXT, occurred_at_ms INTEGER NOT NULL, created_at_ms INTEGER NOT NULL, CHECK(upstream_event_id IS NOT NULL OR event_id IS NOT NULL), CHECK(upstream_event_id IS NULL OR event_id IS NULL OR upstream_event_id=event_id), UNIQUE(source,upstream_event_id)); -- @LIB B
CREATE TABLE IF NOT EXISTS play_event (play_id TEXT PRIMARY KEY, room_id TEXT NOT NULL, play_seq INTEGER NOT NULL CHECK(play_seq>=0), clip_id TEXT NOT NULL, ai_label_state TEXT NOT NULL DEFAULT 'present' CHECK(ai_label_state IN('present','absent')), emergency_stop INTEGER NOT NULL DEFAULT 0 CHECK(emergency_stop IN(0,1)), user_hash TEXT, text_redacted TEXT, occurred_at_ms INTEGER NOT NULL, created_at_ms INTEGER NOT NULL, UNIQUE(room_id,play_seq)); -- @LIB B

-- ---------------------------------------------------------------------------
-- A library: content production (this round: instantiated and written)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS content_batch (batch_id TEXT PRIMARY KEY, trigger_source TEXT NOT NULL CHECK(trigger_source IN('scheduler','manual')), spec_profile TEXT NOT NULL DEFAULT 'bake' CHECK(spec_profile IN('bake','alpha')), state TEXT NOT NULL DEFAULT 'DRAFT' CHECK(state IN('DRAFT','RUNNING','PUBLISHED','FAILED','PAUSED')), clip_count INTEGER NOT NULL DEFAULT 0 CHECK(clip_count>=0), job_ids_json TEXT NOT NULL DEFAULT '[]', consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK(consecutive_failures>=0), paused_at_ms INTEGER, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL); -- @LIB A
CREATE TABLE IF NOT EXISTS content_job (job_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES content_batch(batch_id) ON DELETE RESTRICT, clip_id TEXT NOT NULL, contract_id TEXT, stage TEXT NOT NULL DEFAULT 'DRAFT' CHECK(stage IN('DRAFT','SCRIPTED','TTS_DONE','RENDERED','NORMALIZED','COMPOSED','QC_PASSED','PUBLISHED','FAILED')), attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 2), state TEXT NOT NULL DEFAULT 'RUNNING' CHECK(state IN('RUNNING','FAILED','PUBLISHED')), input_hash TEXT NOT NULL, output_ref TEXT, last_event_ms INTEGER NOT NULL, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL); -- @LIB A
CREATE TABLE IF NOT EXISTS job_stage_event (idem_key TEXT PRIMARY KEY, stage_idem_key TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES content_job(job_id) ON DELETE RESTRICT, stage TEXT NOT NULL CHECK(stage IN('DRAFT','SCRIPTED','TTS_DONE','RENDERED','NORMALIZED','COMPOSED','QC_PASSED','PUBLISHED')), attempt INTEGER NOT NULL CHECK(attempt BETWEEN 1 AND 2), event_type TEXT NOT NULL CHECK(event_type IN('enter','success','fail','skip')), input_hash TEXT NOT NULL, output_ref TEXT, elapsed_ms INTEGER, occurred_at_ms INTEGER NOT NULL, created_at_ms INTEGER NOT NULL, UNIQUE(job_id,stage,attempt,event_type)); -- @LIB A
CREATE TABLE IF NOT EXISTS content_contract (contract_id TEXT PRIMARY KEY, clip_id TEXT NOT NULL, schema_version TEXT NOT NULL, spec_profile TEXT NOT NULL CHECK(spec_profile IN('bake','alpha')), semantic_intent TEXT NOT NULL, semantic_role TEXT NOT NULL CHECK(semantic_role IN('ack','core','tail','repeat','single')), semantic_topic TEXT NOT NULL, bundle_version TEXT NOT NULL DEFAULT '', ref_versions_json TEXT NOT NULL, media_sha256 TEXT NOT NULL CHECK(length(media_sha256)=64), media_fps INTEGER NOT NULL CHECK(media_fps>=24), seam_ms INTEGER NOT NULL CHECK(seam_ms>=350), produced_by TEXT NOT NULL, transcript_speech TEXT NOT NULL, transcript_product TEXT NOT NULL, compliance_review TEXT NOT NULL CHECK(compliance_review='pass'), review_mark TEXT NOT NULL, implicit_label_json TEXT NOT NULL, ai_label_required INTEGER NOT NULL CHECK(ai_label_required=1), license_id TEXT, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL, UNIQUE(clip_id,schema_version,bundle_version)); -- @LIB A
CREATE TABLE IF NOT EXISTS license_ledger (license_id TEXT PRIMARY KEY, clip_id TEXT NOT NULL, issuer TEXT NOT NULL, granted_at_ms INTEGER NOT NULL, expires_at_ms INTEGER NOT NULL, revoked_at_ms INTEGER, status TEXT NOT NULL DEFAULT 'active' CHECK(status IN('active','expired','revoked')), revoke_policy TEXT NOT NULL DEFAULT 'hard_offline' CHECK(revoke_policy IN('hard_offline','soft')), created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL); -- @LIB A
CREATE TABLE IF NOT EXISTS qc_review (review_id TEXT PRIMARY KEY, clip_id TEXT NOT NULL, job_id TEXT REFERENCES content_job(job_id) ON DELETE SET NULL, contract_id TEXT, spec_profile TEXT NOT NULL CHECK(spec_profile IN('bake','alpha')), checks_json TEXT NOT NULL, result TEXT NOT NULL CHECK(result IN('pass','fail')), implicit_label_checked INTEGER NOT NULL DEFAULT 0 CHECK(implicit_label_checked IN(0,1)), reviewer TEXT NOT NULL DEFAULT 'auto' CHECK(reviewer IN('auto','spot_check')), created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL); -- @LIB A
CREATE TABLE IF NOT EXISTS cost_ledger (cost_id TEXT PRIMARY KEY, batch_id TEXT, job_id TEXT REFERENCES content_job(job_id) ON DELETE SET NULL, kind TEXT NOT NULL CHECK(kind IN('ffmpeg','storage','provider','other')), amount_micros INTEGER CHECK(amount_micros IS NULL OR amount_micros>=0), currency TEXT NOT NULL DEFAULT 'CNY', provider_mode TEXT NOT NULL DEFAULT 'real' CHECK(provider_mode='real'), budget_tag TEXT, detail_json TEXT, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL); -- @LIB A
CREATE TABLE IF NOT EXISTS ref_data_registry (ref_type TEXT NOT NULL CHECK(ref_type IN('template','variable_slot','expression_variant','lexicon','product_db')), ref_version TEXT NOT NULL, payload_json TEXT NOT NULL, content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64), capacity_count INTEGER NOT NULL DEFAULT 0 CHECK(capacity_count>=0), locked INTEGER NOT NULL DEFAULT 1 CHECK(locked IN(0,1)), created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL, PRIMARY KEY(ref_type,ref_version)); -- @LIB A
CREATE TABLE IF NOT EXISTS intent_taxonomy (intent TEXT NOT NULL, ref_version TEXT NOT NULL, keywords_json TEXT NOT NULL, topic TEXT NOT NULL, role TEXT NOT NULL, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL, PRIMARY KEY(intent,ref_version)); -- @LIB A

-- ---------------------------------------------------------------------------
-- ALL libraries: one independent copy each
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bundle_version (bundle_version TEXT PRIMARY KEY, bundle_id TEXT NOT NULL, content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64), state TEXT NOT NULL DEFAULT 'built' CHECK(state IN('built','active','superseded','rejected','retained')), prev_version TEXT, ref_count INTEGER NOT NULL DEFAULT 0 CHECK(ref_count>=0), retained_until_ms INTEGER, projection_dirty INTEGER NOT NULL DEFAULT 0 CHECK(projection_dirty IN(0,1)), checksums_sha256 TEXT, clip_count INTEGER NOT NULL DEFAULT 0, implicit_label_count INTEGER NOT NULL DEFAULT 0, activated_at_ms INTEGER, created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL, UNIQUE(bundle_id,content_sha256)); -- @LIB ALL
CREATE TABLE IF NOT EXISTS event_idem (idem_key TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN('JOB','EVT','BND','REQ')), decision_json TEXT NOT NULL, hit_count INTEGER NOT NULL DEFAULT 0 CHECK(hit_count>=0), created_at_ms INTEGER NOT NULL, last_hit_at_ms INTEGER NOT NULL, CHECK((kind='JOB' AND idem_key LIKE 'JOB-%') OR (kind='EVT' AND idem_key LIKE 'EVT-%') OR (kind='BND' AND idem_key LIKE 'BND-%') OR (kind='REQ' AND idem_key LIKE 'REQ-%'))); -- @LIB ALL
CREATE TABLE IF NOT EXISTS clip_hash_archive (clip_id TEXT NOT NULL, media_sha256 TEXT NOT NULL CHECK(length(media_sha256)=64), contract_id TEXT, bundle_version TEXT, retired_at_ms INTEGER, created_at_ms INTEGER NOT NULL, PRIMARY KEY(clip_id,media_sha256)); -- @LIB ALL
CREATE TABLE IF NOT EXISTS audit_event (audit_id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE, event_type TEXT NOT NULL CHECK(event_type IN('bundle_import','takeover','ai_label_change','spot_check','license_change','policy_change','rollback','output_guard_block')), action TEXT NOT NULL, actor TEXT NOT NULL, actor_role TEXT NOT NULL, actor_source TEXT NOT NULL CHECK(actor_source IN('console','http','sensitive_topic','output_guard','watchdog','gate')), subject_type TEXT, subject_id TEXT, target_clip_id TEXT, bundle_version TEXT, result TEXT NOT NULL CHECK(result IN('pass','block','restore','degrade','error')), reason TEXT, matched_rule TEXT, request_ts_ms INTEGER, effective_ts_ms INTEGER, latency_ms INTEGER CHECK(latency_ms IS NULL OR latency_ms>=0), elapsed_ms INTEGER, policy_version TEXT, trace_id TEXT NOT NULL, room_id TEXT NOT NULL DEFAULT 'default', before_json TEXT, after_json TEXT, occurred_at INTEGER NOT NULL, created_at INTEGER NOT NULL, env TEXT NOT NULL CHECK(env IN('GRAY','LIVE')), action_kind TEXT CHECK(action_kind IS NULL OR action_kind IN('emergency_stop','legacy_takeover','other')), CHECK(length(actor)>0 AND length(actor_role)>0 AND length(actor_source)>0), CHECK(actor_role<>'scheduler'), CHECK(actor_role<>'auditor' OR event_type='spot_check'), CHECK(event_type NOT IN('takeover','ai_label_change','output_guard_block') OR actor_role IN('operator','gate'))); -- @LIB ALL
CREATE TABLE IF NOT EXISTS schema_version (version TEXT PRIMARY KEY, applied_at_ms INTEGER NOT NULL, script_hash TEXT NOT NULL CHECK(length(script_hash)=64), result TEXT NOT NULL CHECK(result IN('success','failed','rolled_back')), detail TEXT, created_at_ms INTEGER NOT NULL); -- @LIB ALL

-- ---------------------------------------------------------------------------
-- M library: monitor DB (append-only delivery log; kept as DDL this round)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS alert_event (alert_id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL, severity TEXT NOT NULL CHECK(severity IN('info','warn','critical')), channel TEXT NOT NULL CHECK(channel IN('webhook','deadman')), room_id TEXT NOT NULL DEFAULT 'default', trace_id TEXT, detail_json TEXT, delivered INTEGER NOT NULL DEFAULT 0 CHECK(delivered IN(0,1)), occurred_at INTEGER NOT NULL, created_at INTEGER NOT NULL); -- @LIB M

-- ---------------------------------------------------------------------------
-- Indexes (no @LIB tag = every library; index targets are tagged above)
-- ---------------------------------------------------------------------------
CREATE UNIQUE INDEX IF NOT EXISTS ux_bundle_single_active ON bundle_version(state) WHERE state='active'; -- @LIB ALL
CREATE INDEX IF NOT EXISTS ix_audit_filter ON audit_event(env,audit_id,event_type,actor,subject_id); -- @LIB ALL
CREATE INDEX IF NOT EXISTS ix_job_resume ON content_job(batch_id,stage,state); -- @LIB A
CREATE INDEX IF NOT EXISTS ix_contract_clip ON content_contract(clip_id,schema_version); -- @LIB A
CREATE INDEX IF NOT EXISTS ix_contract_semantic ON content_contract(semantic_intent,semantic_role,semantic_topic); -- @LIB A
CREATE INDEX IF NOT EXISTS ix_qc_clip ON qc_review(clip_id,result); -- @LIB A
CREATE INDEX IF NOT EXISTS ix_license_expiry ON license_ledger(expires_at_ms,status); -- @LIB A
CREATE INDEX IF NOT EXISTS ix_bundle_sha ON bundle_version(content_sha256); -- @LIB ALL
CREATE INDEX IF NOT EXISTS ix_hash_archive_sha ON clip_hash_archive(media_sha256); -- @LIB ALL
CREATE INDEX IF NOT EXISTS ix_cost_batch ON cost_ledger(batch_id,kind); -- @LIB A
CREATE INDEX IF NOT EXISTS ix_broadcast_ts ON broadcast_event(occurred_at_ms); -- @LIB B
CREATE INDEX IF NOT EXISTS ix_play_ts ON play_event(occurred_at_ms); -- @LIB B
CREATE INDEX IF NOT EXISTS ix_alert_retention ON alert_event(occurred_at,alert_id); -- @LIB M

-- ---------------------------------------------------------------------------
-- Append-only triggers (double trigger per table: forbid UPDATE and DELETE)
-- ---------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_audit_no_update BEFORE UPDATE ON audit_event BEGIN SELECT RAISE(ABORT,'audit_event append-only: UPDATE forbidden'); END; -- @LIB ALL
CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete BEFORE DELETE ON audit_event BEGIN SELECT RAISE(ABORT,'audit_event append-only: DELETE forbidden'); END; -- @LIB ALL
CREATE TRIGGER IF NOT EXISTS trg_alert_no_update BEFORE UPDATE ON alert_event BEGIN SELECT RAISE(ABORT,'alert_event append-only: UPDATE forbidden'); END; -- @LIB M
CREATE TRIGGER IF NOT EXISTS trg_alert_no_delete BEFORE DELETE ON alert_event BEGIN SELECT RAISE(ABORT,'alert_event append-only: DELETE forbidden'); END; -- @LIB M
